"""Reads and checks the user's settings.

Settings come from exactly one of these places, and are never mixed:

1. config.yml
2. The v1 settings, in .env or as environment variables in the compose file. If a setting is
   in both, the environment variable wins, as in v1
3. The defaults below

A mistake in config.yml raises SettingsError. The v1 settings are treated more gently, so that
an install which worked in v1 keeps working: what v1 put up with becomes a note instead.
"""

import difflib
import io
import ipaddress
import math
import os
import re
import sys
from dataclasses import dataclass, fields, replace
from pathlib import Path

import yaml
from dotenv import dotenv_values
from dotenv.parser import parse_stream

MY_DNS_SERVER = "My_DNS_Server" # Label of the user's own DNS server in DNS_Stats


@dataclass(frozen=True)
class DnsServer:
    name: str
    address: str
    port: int = 53


@dataclass(frozen=True)
class SpeedTest:
    enabled: bool = False
    interval_seconds: float = 6 * 60 * 60


@dataclass(frozen=True)
class Weights: # Share of the score each measurement can take away
    loss: float = 0.6
    latency: float = 0.15
    jitter: float = 0.2
    dns_latency: float = 0.05


@dataclass(frozen=True)
class Thresholds: # Values at which each measurement takes away its full share
    loss: float = 5 # Percent
    latency: float = 100 # Milliseconds, as are the rest
    jitter: float = 30
    dns_latency: float = 100


@dataclass(frozen=True)
class Settings:
    sites: tuple[str, ...] = ("google.com", "cloudflare.com", "facebook.com", "microsoft.com", "apple.com")
    dns_test_site: str = "google.com"
    dns_servers: tuple[DnsServer, ...] = ( # Without the user's own
        DnsServer("Google_DNS", "8.8.8.8"),
        DnsServer("Quad9_DNS", "9.9.9.9"),
        DnsServer("CloudFlare_DNS", "1.1.1.1"),
    )
    my_dns_server: DnsServer = DnsServer(MY_DNS_SERVER, "8.8.8.8") # The one that counts towards the score
    router: str | None = None
    speed_test: SpeedTest = SpeedTest()
    weights: Weights = Weights()
    thresholds: Thresholds = Thresholds()
    source: str = "the defaults"
    notes: tuple[str, ...] = () # Things the user should know, for the log

    @property
    def all_dns_servers(self):
        return (*self.dns_servers, self.my_dns_server)


DEFAULTS = Settings()


class SettingsError(Exception):
    """The settings can't be used. The message is written for the user."""


class Invalid(Exception):
    """One value is wrong. The message completes a sentence that starts with the setting's name."""


def load_settings(folder=".", environ=os.environ):
    folder = Path(folder)
    config, env = folder / "config.yml", folder / ".env"
    in_environ = [name for name in V1_SETTINGS if name in environ]

    if config.exists():
        settings = read_config(config)
        ignored = [".env"] * env.exists() + ["the compose file"] * bool(in_environ)
        if not ignored:
            return settings
        note = f"Using config.yml, so the old settings in {' and '.join(ignored)} are ignored."
        return replace(settings, notes=(note,))

    for name in ("config.yaml", "config.yml.txt"): # Otherwise the file would silently have no effect
        if (folder / name).exists():
            raise SettingsError(f"Found {name}, but the settings file must be called config.yml. Rename it and start Netprobe again.")

    if env.exists() or in_environ:
        return read_v1(env, environ)

    return DEFAULTS


def load_or_stop(folder=".", environ=os.environ):
    try:
        return load_settings(folder, environ)
    except SettingsError as error:
        sys.exit(f"Netprobe can't start.\n\n{error}")


# Checks, used for both kinds of settings


def shown(value):
    return f'"{value}"' if isinstance(value, str) else str(value).lower() if isinstance(value, bool) else str(value)


def is_ip(value, kind=ipaddress.ip_address):
    try:
        kind(value)
        return True
    except ValueError:
        return False


def check_text(value):
    if not isinstance(value, str):
        raise Invalid(f'must be text, but it is {shown(value) if not isinstance(value, (dict, list)) else "a list or group"}. Put it in quotes if it is a number or a word like "yes"')
    if not value.strip():
        raise Invalid("is empty. Enter a value")
    return value.strip()


def check_site(value):
    value = check_text(value)
    if value.lower() == "all":
        raise Invalid('can\'t be "all", as Netprobe uses that name for the average of all sites')
    if "/" in value or ":" in value:
        raise Invalid(f"must be only the site's name, such as google.com, without https:// or anything after the name. It is {shown(value)}")
    looks_like_ip = re.fullmatch(r"[\d.]+", value)
    if looks_like_ip and not is_ip(value, ipaddress.IPv4Address):
        raise Invalid(f"is not a valid address: {shown(value)}. An address has four numbers from 0 to 255, such as 1.1.1.1")
    if len(value) > 253 or not re.fullmatch(r"\w([\w-]*\w)?(\.\w([\w-]*\w)?)*", value):
        raise Invalid(f"is not a valid site name: {shown(value)}. Use a name such as google.com")
    return value


def check_test_site(value):
    value = check_site(value)
    if is_ip(value):
        raise Invalid(f"must be a name such as google.com, not an address, because it is used to test name lookups. It is {shown(value)}")
    return value


def check_dns_address(value):
    value = check_text(value)
    if not is_ip(value):
        raise Invalid(f"must be the DNS server's IP address, such as 192.168.1.1, but it is {shown(value)}")
    return value


def check_router(value):
    value = check_text(value)
    if not is_ip(value, ipaddress.IPv4Address):
        raise Invalid(f"must be your router's IP address, such as 192.168.1.1, but it is {shown(value)}")
    return value


def check_switch(value):
    if not isinstance(value, bool):
        raise Invalid("must be true or false, without quotes")
    return value


def number(low, high, whole=False):
    kind = "whole number" if whole else "number"

    def check(value):
        if isinstance(value, bool) or not isinstance(value, int if whole else (int, float)):
            quotes = ", without quotes" if isinstance(value, str) else ""
            raise Invalid(f"must be a {kind} from {low} to {high}{quotes}")
        if not low <= value <= high: # Also catches "not a number"
            raise Invalid(f"must be a {kind} from {low} to {high}, but it is {value}")
        return value

    return check


def adds_up(weights):
    return math.isclose(sum(vars(weights).values()), 1, abs_tol=1e-6)


def total(weights):
    return f"{sum(vars(weights).values()):.6g}"


# config.yml


class Loader(yaml.SafeLoader):
    """Refuses a setting that is entered twice, as YAML would silently use the last one."""

    def construct_mapping(self, node, deep=False):
        lines = {}
        for key, _ in node.value:
            if not isinstance(key, yaml.ScalarNode):
                continue
            line = key.start_mark.line + 1
            if key.value in lines:
                raise SettingsError(f'config.yml has "{key.value}" twice, on lines {lines[key.value]} and {line}. Remove one of them.')
            lines[key.value] = line
        return super().construct_mapping(node, deep)


def read_file(path):
    if path.is_dir():
        raise SettingsError(
            f"{path.name} is a folder, but it must be a file. Docker creates a folder when the compose file "
            f"mentions a file that doesn't exist. Delete the folder, create the file and start Netprobe again."
        )
    try:
        return path.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError:
        raise SettingsError(f"{path.name} can't be read as text. Open it in a text editor and save it with the encoding UTF-8.") from None
    except OSError as error:
        raise SettingsError(f"{path.name} can't be opened: {error.strerror}. Check that Netprobe is allowed to read it.") from None


def parse_yaml(text):
    try:
        return yaml.load(text, Loader)
    except yaml.MarkedYAMLError as error:
        mark = error.problem_mark or error.context_mark
        lines = text.splitlines()
        number = min(mark.line, len(lines) - 1)
        if "\t" in lines[number]:
            hint = "The line contains a tab. Use spaces instead."
        else:
            hint = ("Check this line and the one above it. Settings look like \"name: value\", with a space after the colon, "
                    "items in a list start with \"- \", and lines that belong together start with the same number of spaces.")
        raise SettingsError(f"config.yml can't be understood at line {number + 1}:\n\n    {lines[number].strip()}\n\n{hint}") from None
    except yaml.YAMLError:
        raise SettingsError("config.yml contains characters that aren't allowed. Open it in a text editor and save it as plain text with the encoding UTF-8.") from None
    except ValueError as error: # For example a date that doesn't exist
        raise SettingsError(f"config.yml contains a value that can't be understood: {error}. Put the value in quotes if it is text.") from None


class ConfigReader:
    """Collects every mistake, so that the user can fix them all at once."""

    def __init__(self):
        self.problems = []

    def problem(self, path, message):
        self.problems.append(f"{path[0].upper() + path[1:] if path.startswith('item ') else path} {message}.")

    def group(self, data, path, known):
        if data is None: # Everything in it is commented out
            return {}
        if not isinstance(data, dict):
            self.problem(path or "The file", f"must contain settings such as \"{known[0]}: ...\", each on its own line")
            return {}
        for key in data:
            if key not in known:
                close = difflib.get_close_matches(str(key).lower(), known, 1)
                hint = f'Did you mean "{close[0]}"?' if close else f"The settings {'here' if path else 'in config.yml'} are: {', '.join(known)}"
                self.problems.append(f"{join(path, key)} is not a setting that Netprobe knows. {hint}")
        return {key: value for key, value in data.items() if key in known}

    def value(self, group, path, key, check, default):
        if key not in group:
            return default
        if group[key] is None:
            self.problem(join(path, key), "has no value. Enter one, or remove the line to use the default")
            return default
        return self.checked(join(path, key), check, group[key], default)

    def checked(self, path, check, value, default=None):
        try:
            return check(value)
        except Invalid as error:
            self.problem(path, error)
            return default

    def items(self, group, path, key):
        """The entries of a list with a name for each, or None if the setting is missing or isn't a list"""
        def check(value):
            if not isinstance(value, list):
                raise Invalid('must be a list, with each item on its own line starting with "- "')
            return value

        items = self.value(group, path, key, check, None)
        return None if items is None else [(f"item {n} of {join(path, key)}", item) for n, item in enumerate(items, 1)]

    def numbers(self, group, path, key, default, check):
        names = [field.name for field in fields(default)]
        path, data = join(path, key), group.get(key)
        data = self.group(data, path, names)
        return type(default)(**{name: self.value(data, path, name, check(name), getattr(default, name)) for name in names})


def join(path, key):
    if path.startswith("item "):
        return f"{key} in {path}"
    return f"{path}.{key}" if path else str(key)


def read_config(path):
    reader = ConfigReader()
    data = reader.group(parse_yaml(read_file(path)), "", ("sites", "dns", "router", "speed_test", "score"))

    dns = reader.group(data.get("dns"), "dns", ("test_site", "my_server", "servers"))
    speed_test = reader.group(data.get("speed_test"), "speed_test", ("enabled", "interval_hours"))
    score = reader.group(data.get("score"), "score", ("weights", "thresholds"))

    if data.get("router") is None: # Optional, so it may be left empty
        data.pop("router", None)

    before = len(reader.problems)
    weights = reader.numbers(score, "score", "weights", DEFAULTS.weights, lambda name: number(0, 1))
    if len(reader.problems) == before and not adds_up(weights):
        values = ", ".join(f"{name} {value}" for name, value in vars(weights).items())
        reader.problem("score.weights", f"must add up to 1, but they add up to {total(weights)} ({values}). Any weight you leave out keeps its default")

    settings = Settings(
        sites=config_sites(reader, data),
        dns_test_site=reader.value(dns, "dns", "test_site", check_test_site, DEFAULTS.dns_test_site),
        dns_servers=config_dns_servers(reader, dns),
        my_dns_server=config_my_dns_server(reader, dns),
        router=reader.value(data, "", "router", check_router, None),
        speed_test=SpeedTest(
            enabled=reader.value(speed_test, "speed_test", "enabled", check_switch, False),
            interval_seconds=reader.value(speed_test, "speed_test", "interval_hours", number(0.25, 168), 6) * 3600,
        ),
        weights=weights,
        thresholds=reader.numbers(score, "score", "thresholds", DEFAULTS.thresholds, lambda name: number(0.1, 100 if name == "loss" else 10000)),
        source="config.yml",
    )

    if reader.problems:
        raise SettingsError("config.yml needs to be fixed:\n\n" + "\n".join(f"- {problem}" for problem in reader.problems))

    return settings


def config_sites(reader, data):
    items = reader.items(data, "", "sites")
    if items is None:
        return DEFAULTS.sites
    if not items:
        reader.problem("sites", "is empty. Enter at least one site, or remove the line to use the default sites")

    sites = []
    for path, item in items:
        site = reader.checked(path, check_site, item)
        if site and site.lower() in [other.lower() for other in sites]:
            reader.problem(path, f"is {shown(site)}, which is already in the list. Remove one of them")
        elif site:
            sites.append(site)
    return tuple(sites)


def config_dns_servers(reader, dns):
    items = reader.items(dns, "dns", "servers")
    if items is None:
        return DEFAULTS.dns_servers

    servers = []
    for path, item in items:
        before = len(reader.problems)
        item = reader.group(item, path, ("name", "address", "port"))
        if len(reader.problems) == before:
            for key in ("name", "address"):
                if key not in item:
                    reader.problem(path, f'has no {key}. Each DNS server needs a name and an address')
        name = reader.value(item, path, "name", check_text, None)
        address = reader.value(item, path, "address", check_dns_address, None)
        port = reader.value(item, path, "port", number(1, 65535, whole=True), 53)
        if name == MY_DNS_SERVER:
            reader.problem(path, f"can't be called {MY_DNS_SERVER}, as that name is for your own DNS server. Enter it under dns.my_server instead")
        elif name and name in [server.name for server in servers]:
            reader.problem(path, f"is called {shown(name)}, like another server in the list. Give each server its own name")
        servers.append(DnsServer(name, address, port))
    return tuple(servers)


def config_my_dns_server(reader, dns):
    path, default = "dns.my_server", DEFAULTS.my_dns_server
    before = len(reader.problems)
    server = reader.group(dns.get("my_server"), path, ("address", "port"))
    if server and "address" not in server and len(reader.problems) == before:
        reader.problem(path, "has no address. Enter the IP address of your DNS server")
    return DnsServer(
        MY_DNS_SERVER,
        reader.value(server, path, "address", check_dns_address, default.address),
        reader.value(server, path, "port", number(1, 65535, whole=True), default.port),
    )


# v1 settings

# Any other name in a v1 .env, such as REDIS_URL or PROBE_COUNT, means nothing in v2 and is ignored
V1_SETTINGS = (
    "SITES", "DNS_TEST_SITE",
    *(f"DNS_NAMESERVER_{n}{suffix}" for n in range(1, 5) for suffix in ("", "_IP")),
    *(f"{kind}_{field.name}" for kind in ("weight", "threshold") for field in fields(Weights)),
    "SPEEDTEST_ENABLED", "SPEEDTEST_INTERVAL",
)


class V1Reader:

    def __init__(self, path, environ):
        self.notes, self.problems = [], []
        self.values, self.places = {}, {} # A setting that isn't in either place isn't in here

        if path.exists():
            text = read_file(path)
            for binding in parse_stream(io.StringIO(text)):
                if binding.error:
                    self.notes.append(f"Line {binding.original.line} of .env can't be understood and is ignored.")
            for name, value in dotenv_values(stream=io.StringIO(text)).items():
                if name in V1_SETTINGS and value is not None:
                    self.values[name], self.places[name] = value.strip(), ".env"

        for name in V1_SETTINGS:
            if name in environ:
                self.values[name], self.places[name] = environ[name].strip(), "the compose file"

        self.source = " and ".join(place for place in (".env", "the compose file") if place in self.places.values()) or ".env"

    def name(self, name):
        return f"{name} in {self.places[name]}"

    def value(self, name, check, default): # An empty setting counts as not set
        if not self.values.get(name):
            return default
        try:
            return check(self.values[name])
        except Invalid as error:
            self.problems.append(f"{self.name(name)} {error}.")
            return default


def v1_number(value):
    try:
        value = float(value)
    except ValueError:
        raise Invalid(f"must be a number, but it is {shown(value)}") from None
    if not math.isfinite(value):
        raise Invalid("must be a normal number")
    return value


def v1_positive_number(value):
    result = v1_number(value)
    if result <= 0:
        raise Invalid(f"must be more than 0, but it is {value}")
    return result


def read_v1(path, environ):
    reader = V1Reader(path, environ)

    weights = Weights(**{
        field.name: reader.value(f"weight_{field.name}", v1_number, field.default) for field in fields(Weights)
    })
    if not adds_up(weights) or min(vars(weights).values()) < 0:
        reader.notes.append(
            f"The score weights should be from 0 to 1 and add up to 1, but they add up to {total(weights)}. The score is still "
            "worked out with them, as in v1, but it may be misleading. Fix the settings that start with weight_."
        )

    # The user's own server comes first, so that it keeps its name if another has the same one
    mine = DnsServer(
        reader.values.get("DNS_NAMESERVER_4") or MY_DNS_SERVER,
        reader.value("DNS_NAMESERVER_4_IP", check_dns_address, DEFAULTS.my_dns_server.address),
    )

    settings = Settings(
        sites=v1_sites(reader),
        dns_test_site=reader.value("DNS_TEST_SITE", check_test_site, DEFAULTS.dns_test_site),
        dns_servers=v1_dns_servers(reader, mine),
        my_dns_server=mine,
        speed_test=v1_speed_test(reader),
        weights=weights,
        thresholds=Thresholds(**{
            field.name: reader.value(f"threshold_{field.name}", v1_positive_number, field.default) for field in fields(Thresholds)
        }),
        source=reader.source,
        notes=tuple(reader.notes),
    )

    if reader.problems:
        raise SettingsError("These settings need to be fixed:\n\n" + "\n".join(f"- {problem}" for problem in reader.problems))

    return settings


def v1_sites(reader):
    if not reader.values.get("SITES"):
        return DEFAULTS.sites

    sites = []
    for item in filter(None, (site.strip() for site in reader.values["SITES"].split(","))):
        try:
            site = check_site(item)
        except Invalid as error: # v1 always showed it as down
            reader.notes.append(f"{item} is left out of the sites. An entry of {reader.name('SITES')} {error}.")
            continue
        if site not in sites:
            sites.append(site)

    if not sites:
        reader.problems.append(f"{reader.name('SITES')} has no usable sites. Enter names such as google.com, separated by commas.")
    return tuple(sites)


def v1_dns_servers(reader, mine):
    servers = []
    for n, default in enumerate(DEFAULTS.dns_servers, 1):
        name_setting, address_setting = f"DNS_NAMESERVER_{n}", f"DNS_NAMESERVER_{n}_IP"
        name, address = reader.values.get(name_setting), reader.values.get(address_setting)

        if address == "": # The only way to have fewer servers in v1 settings
            continue
        if address is None:
            if name and name != default.name:
                reader.notes.append(f"{name} is left out of the DNS servers, because {address_setting} is not set.")
                continue
            address = default.address
        name = name or (default.name if address == default.address else address)

        try:
            check_dns_address(address)
        except Invalid as error: # v1 always showed it as failed
            reader.notes.append(f"{name} is left out of the DNS servers. {reader.name(address_setting)} {error}.")
            continue
        if name in [server.name for server in (mine, *servers)]:
            reader.notes.append(f"{address_setting} is left out of the DNS servers, because another server is also called {name}.")
            continue
        servers.append(DnsServer(name, address))
    return tuple(servers)


def v1_speed_test(reader):
    enabled = reader.values.get("SPEEDTEST_ENABLED", "").lower()
    if enabled not in ("true", "1", "t"): # The same values as in v1
        if enabled not in ("", "false", "0", "f", "no", "off"):
            reader.notes.append(f'The speed test is off, because {reader.name("SPEEDTEST_ENABLED")} is "{enabled}". Set it to "True" to turn it on.')
        return DEFAULTS.speed_test # The interval doesn't matter, so don't complain about it
    return SpeedTest(True, reader.value("SPEEDTEST_INTERVAL", v1_positive_number, DEFAULTS.speed_test.interval_seconds))
