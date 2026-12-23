from dataclasses import replace

import pytest
from conftest import ROOT

from netprobe.settings import (
    DEFAULTS, DnsServer, Settings, SettingsError, SpeedTest, Thresholds, Weights, load_or_stop, load_settings,
)

V1_ENV = (ROOT / "tests" / "v1.env").read_text(encoding="utf-8") # The .env that came with v1
V1_SITES = ("google.com", "facebook.com", "twitter.com", "youtube.com", "amazon.com")


@pytest.fixture
def load(tmp_path):
    def run(config=None, env=None, environ=None):
        for name, content in (("config.yml", config), (".env", env)):
            if content is not None:
                (tmp_path / name).write_bytes(content if isinstance(content, bytes) else content.encode())
        return load_settings(tmp_path, environ or {})
    return run


@pytest.fixture
def error(load):
    def run(*args, **kwargs):
        with pytest.raises(SettingsError) as caught:
            load(*args, **kwargs)
        return str(caught.value)
    return run


# Where the settings come from


def test_defaults_without_any_file(load):
    settings = load()
    assert settings == DEFAULTS
    assert settings.sites == ("google.com", "cloudflare.com", "facebook.com", "microsoft.com", "apple.com")
    assert settings.my_dns_server == DnsServer("My_DNS_Server", "8.8.8.8", 53)
    assert settings.router is None
    assert settings.speed_test == SpeedTest(False, 6 * 60 * 60)


def test_config_is_never_mixed_with_the_old_settings(load):
    settings = load("dns: {test_site: example.org}", V1_ENV, {"threshold_loss": "50"})
    assert settings.sites == DEFAULTS.sites
    assert settings.thresholds == DEFAULTS.thresholds
    assert settings.source == "config.yml"
    assert settings.notes == ("Using config.yml, so the old settings in .env and the compose file are ignored.",)


def test_mistake_in_config_does_not_fall_back_to_env(error):
    assert "config.yml" in error("sites: 5", V1_ENV)


# config.yml


def test_full_config(load):
    assert load("""
sites: [example.com, 1.1.1.1, a.example, b.example, c.example, d.example]
dns:
  test_site: example.org
  my_server: {address: 192.168.1.1, port: 5353}
  servers:
    - {name: One, address: 10.0.0.1}
    - {name: Two, address: 10.0.0.2, port: 54}
    - {name: Three, address: 10.0.0.3}
    - {name: Four, address: 10.0.0.4}
    - {name: Five, address: "2620:fe::fe"}
router: 192.168.1.254
speed_test: {enabled: true, interval_hours: 1.5}
score:
  weights: {loss: 0.4, latency: 0.3, jitter: 0.2, dns_latency: 0.1}
  thresholds: {loss: 2.5, latency: 200, jitter: 40, dns_latency: 50}
""") == Settings(
        sites=("example.com", "1.1.1.1", "a.example", "b.example", "c.example", "d.example"),
        dns_test_site="example.org",
        dns_servers=(
            DnsServer("One", "10.0.0.1"), DnsServer("Two", "10.0.0.2", 54), DnsServer("Three", "10.0.0.3"),
            DnsServer("Four", "10.0.0.4"), DnsServer("Five", "2620:fe::fe"),
        ),
        my_dns_server=DnsServer("My_DNS_Server", "192.168.1.1", 5353),
        router="192.168.1.254",
        speed_test=SpeedTest(True, 5400),
        weights=Weights(0.4, 0.3, 0.2, 0.1),
        thresholds=Thresholds(2.5, 200, 40, 50),
        source="config.yml",
    )


def test_minimal_config_uses_defaults_for_the_rest(load):
    assert load("sites:\n  - example.com") == replace(DEFAULTS, sites=("example.com",), source="config.yml")


@pytest.mark.parametrize("config", ["", "# Only comments\n", "dns:\nrouter:\nspeed_test:\nscore:\n  weights:\n"])
def test_empty_config_uses_the_defaults(load, config):
    assert load(config) == replace(DEFAULTS, source="config.yml")


def test_example_config_matches_the_defaults(load):
    example = (ROOT / "config.example.yml").read_text(encoding="utf-8")
    assert load(example) == replace(DEFAULTS, source="config.yml")
    with_router = load(example.replace("# router:", "router:"))
    assert with_router.router == "192.168.1.1"


def test_only_my_own_dns_server(load):
    settings = load("dns: {servers: [], my_server: {address: 192.168.1.1}}")
    assert settings.all_dns_servers == (DnsServer("My_DNS_Server", "192.168.1.1"),)


@pytest.mark.parametrize("config,expected", [
    # Unknown and misspelled settings
    ("site: [a.com]", 'site is not a setting that Netprobe knows. Did you mean "sites"?'),
    ("SITES: a.com", 'Did you mean "sites"?'),
    ("banana: 1", "The settings in config.yml are: sites, dns, router, speed_test, score"),
    ("speed_test: {enable: true}", 'speed_test.enable is not a setting that Netprobe knows. Did you mean "enabled"?'),
    ("score: {weights: {los: 1}}", 'score.weights.los is not a setting that Netprobe knows. Did you mean "loss"?'),
    ("dns: {servers: [{name: A, adress: 1.1.1.1}]}", 'adress in item 1 of dns.servers is not a setting that Netprobe knows. Did you mean "address"?'),
    # Wrong types
    ("google.com", "The file must contain settings"),
    ("dns: 8.8.8.8", "dns must contain settings"),
    ("dns: {my_server: 8.8.8.8}", 'dns.my_server must contain settings such as "address: ..."'),
    ("sites: google.com", 'sites must be a list, with each item on its own line starting with "- "'),
    ("sites: [5]", "Item 1 of sites must be text, but it is 5"),
    ("sites: [a.com, no]", "Item 2 of sites must be text, but it is false"),
    ("sites: [a.com, ]\ndns: {servers: [8.8.8.8]}", "Item 1 of dns.servers must contain settings"),
    ("speed_test: {enabled: 'true'}", "speed_test.enabled must be true or false, without quotes"),
    ("speed_test: {interval_hours: '6'}", "speed_test.interval_hours must be a number from 0.25 to 168, without quotes"),
    ("score: {thresholds: {loss: true}}", "score.thresholds.loss must be a number from 0.1 to 100"),
    ("dns: {my_server: {address: 1.1.1.1, port: 53.5}}", "dns.my_server.port must be a whole number from 1 to 65535"),
    # Missing values
    ("sites:", "sites has no value"),
    ("sites: []", "sites is empty"),
    ("sites: ['']", "Item 1 of sites is empty"),
    ("dns: {test_site: }", "dns.test_site has no value"),
    ("dns: {my_server: {port: 54}}", "dns.my_server has no address"),
    ("dns: {servers: [{address: 1.1.1.1}]}", "Item 1 of dns.servers has no name"),
    ("dns: {servers: [{name: A}]}", "Item 1 of dns.servers has no address"),
    # Out of range or impossible values
    ("sites: ['https://google.com']", "must be only the site's name, such as google.com, without https://"),
    ("sites: [google com]", 'is not a valid site name: "google com"'),
    ("sites: ['-f']", "is not a valid site name"),
    ("sites: [1.1.1.256]", "is not a valid address"),
    ("sites: [all]", "the average of all sites"),
    ("sites: [a.com, A.com]", "Item 2 of sites is \"A.com\", which is already in the list"),
    ("router: router.local", "router must be your router's IP address"),
    ("dns: {test_site: 8.8.8.8}", "dns.test_site must be a name such as google.com, not an address"),
    ("dns: {my_server: {address: dns.google}}", "dns.my_server.address must be the DNS server's IP address"),
    ("dns: {servers: [{name: A, address: 1.1.1.1, port: 99999}]}", "port in item 1 of dns.servers must be a whole number from 1 to 65535, but it is 99999"),
    ("dns: {servers: [{name: A, address: 1.1.1.1}, {name: A, address: 1.0.0.1}]}", 'Item 2 of dns.servers is called "A", like another server'),
    ("dns: {servers: [{name: My_DNS_Server, address: 1.1.1.1}]}", "Enter it under dns.my_server instead"),
    ("speed_test: {interval_hours: 0}", "speed_test.interval_hours must be a number from 0.25 to 168, but it is 0"),
    ("score: {thresholds: {latency: 0}}", "score.thresholds.latency must be a number from 0.1 to 10000, but it is 0"),
    ("score: {thresholds: {latency: .nan}}", "score.thresholds.latency must be a number"),
    ("score: {weights: {loss: 60}}", "score.weights.loss must be a number from 0 to 1, but it is 60"),
    ("score: {weights: {loss: 0.5}}", "score.weights must add up to 1, but they add up to 0.9 (loss 0.5, latency 0.15, jitter 0.2, dns_latency 0.05)"),
    # Not valid YAML
    ("sites:\n  - a.com\ndns\n", "config.yml can't be understood at line"),
    ("sites: [a.com", "config.yml can't be understood at line 1"),
    ("dns:\n\ttest_site: a.com", "The line contains a tab. Use spaces instead."),
    ("router: 192.168.1.1\nsites: [a.com]\nrouter: 192.168.1.2", 'config.yml has "router" twice, on lines 1 and 3'),
    ("? [a, b]\n: c", "config.yml can't be understood at line 1"),
    ("router: 2026-13-45", "config.yml contains a value that can't be understood"),
    ("sites: [a\x07.com]", "characters that aren't allowed"),
    (b"# caf\xe9\nsites: [a.com]", "encoding UTF-8"),
])
def test_mistake_is_explained(error, config, expected):
    assert expected in error(config)


def test_all_mistakes_are_reported_together(error):
    message = error("site: [a.com]\nrouter: nope\nspeed_test: {enabled: maybe}")
    assert message.startswith("config.yml needs to be fixed:")
    assert message.count("\n- ") == 3


@pytest.mark.parametrize("name", ["config.yaml", "config.yml.txt"])
def test_wrong_file_name(error, tmp_path, name):
    (tmp_path / name).write_text("sites: [a.com]")
    assert f"Found {name}, but the settings file must be called config.yml" in error(env=V1_ENV)


@pytest.mark.parametrize("name", ["config.yml", ".env"])
def test_folder_instead_of_a_file(error, tmp_path, name):
    (tmp_path / name).mkdir()
    assert f"{name} is a folder, but it must be a file" in error()


def test_stops_with_the_message(load, tmp_path):
    (tmp_path / "config.yml").write_text("router: nope")
    with pytest.raises(SystemExit) as stopped:
        load_or_stop(tmp_path, {})
    assert stopped.value.code.startswith("Netprobe can't start.\n\nconfig.yml needs to be fixed:\n\n- router must be")


# v1 settings


def test_v1_env_as_shipped(load):
    assert load(env=V1_ENV) == Settings(
        sites=V1_SITES,
        dns_test_site="google.com",
        dns_servers=(DnsServer("Google_DNS", "8.8.8.8"), DnsServer("Quad9_DNS", "9.9.9.9"), DnsServer("CloudFlare_DNS", "1.1.1.1")),
        my_dns_server=DnsServer("My_DNS_Server", "8.8.8.8"),
        router=None,
        speed_test=SpeedTest(False),
        weights=Weights(0.6, 0.15, 0.2, 0.05),
        thresholds=Thresholds(5, 100, 30, 100),
        source=".env",
    )


def edited(*changes):
    env = V1_ENV
    for old, new in changes:
        assert env.count(old) == 1, old
        env = env.replace(old, new)
    return env


def test_edited_env(load):
    settings = load(env=edited(
        ('SITES="google.com,facebook.com,', 'SITES="example.com, 1.1.1.1 ,,'),
        ('DNS_TEST_SITE="google.com"', 'DNS_TEST_SITE="example.org"'),
        ('DNS_NAMESERVER_1="Google_DNS"', 'DNS_NAMESERVER_1="Work_DNS"'),
        ('DNS_NAMESERVER_1_IP="8.8.8.8"', 'DNS_NAMESERVER_1_IP="10.0.0.1"'),
        ('DNS_NAMESERVER_4_IP="8.8.8.8"', 'DNS_NAMESERVER_4_IP="192.168.1.1"'),
        ('weight_loss = ".6"', 'weight_loss = ".5"'),
        ('weight_jitter = ".2"', 'weight_jitter=.3'),
        ('threshold_latency = "100"', 'threshold_latency = "250"'),
        ('SPEEDTEST_ENABLED="False"', 'SPEEDTEST_ENABLED="True"'),
        ('PROBE_COUNT="50"', 'PROBE_COUNT="lots"'), # Means nothing in v2
    ))
    assert settings.sites == ("example.com", "1.1.1.1", "twitter.com", "youtube.com", "amazon.com")
    assert settings.dns_test_site == "example.org"
    assert settings.dns_servers[0] == DnsServer("Work_DNS", "10.0.0.1")
    assert settings.my_dns_server == DnsServer("My_DNS_Server", "192.168.1.1")
    assert settings.weights == Weights(0.5, 0.15, 0.3, 0.05)
    assert settings.thresholds == Thresholds(5, 250, 30, 100)
    assert settings.speed_test == SpeedTest(True, 937) # Keeps running as often as in v1
    assert settings.notes == ()


def test_settings_in_the_compose_file(load):
    settings = load(environ={"SITES": "example.com", "DNS_NAMESERVER_4_IP": "192.168.1.1", "PATH": "/bin"})
    assert settings == replace(
        DEFAULTS, sites=("example.com",), my_dns_server=DnsServer("My_DNS_Server", "192.168.1.1"), source="the compose file",
    )


def test_compose_file_wins_over_env_for_the_same_setting(load):
    settings = load(env=V1_ENV, environ={"threshold_loss": "10"})
    assert settings.thresholds.loss == 10
    assert settings.sites == V1_SITES
    assert settings.source == ".env and the compose file"


def test_unrelated_environment_variables_are_not_settings(load):
    assert load(environ={"PATH": "/bin", "REDIS_URL": "redis"}) == DEFAULTS


def test_speed_test_interval(load):
    assert load(environ={"SPEEDTEST_ENABLED": "true"}).speed_test == SpeedTest(True, 6 * 60 * 60)
    assert load(environ={"SPEEDTEST_INTERVAL": "0"}).speed_test == SpeedTest(False) # Off, so the interval doesn't matter


def test_dns_servers_in_v1_settings(load):
    settings = load(environ={"DNS_NAMESERVER_1_IP": "10.0.0.1", "DNS_NAMESERVER_2_IP": "", "DNS_NAMESERVER_4": "Home"})
    assert settings.dns_servers == (DnsServer("10.0.0.1", "10.0.0.1"), DnsServer("CloudFlare_DNS", "1.1.1.1"))
    assert settings.my_dns_server == DnsServer("Home", "8.8.8.8") # Keeps the label it had in v1


@pytest.mark.parametrize("environ,note", [
    ({"weight_loss": "0.5"}, "add up to 0.9"),
    ({"weight_loss": "-0.1", "weight_latency": "0.85"}, "from 0 to 1"),
    ({"SITES": "https://a.com,b.com"}, "https://a.com is left out of the sites"),
    ({"DNS_NAMESERVER_1_IP": "dns.google"}, "dns.google is left out of the DNS servers"),
    ({"DNS_NAMESERVER_1": "Work"}, "DNS_NAMESERVER_1_IP is not set"),
    ({"DNS_NAMESERVER_1": "My_DNS_Server", "DNS_NAMESERVER_1_IP": "8.8.4.4"}, "another server is also called My_DNS_Server"),
    ({"DNS_NAMESERVER_2": "Google_DNS", "DNS_NAMESERVER_2_IP": "9.9.9.9"}, "another server is also called Google_DNS"),
    ({"SPEEDTEST_ENABLED": "yes"}, 'Set it to "True" to turn it on'),
])
def test_what_v1_put_up_with_is_only_noted(load, environ, note):
    notes = load(environ=environ).notes
    assert len(notes) == 1
    assert note in notes[0]


def test_unreadable_line_in_env_is_noted(load):
    settings = load(env='SITES="a.com,b.com\nDNS_TEST_SITE="example.org"\n')
    assert "Line 1 of .env can't be understood" in settings.notes[0]


@pytest.mark.parametrize("environ,expected", [
    ({"threshold_loss": "five"}, 'threshold_loss in the compose file must be a number, but it is "five"'),
    ({"threshold_loss": "0"}, "threshold_loss in the compose file must be more than 0"),
    ({"weight_loss": "nan"}, "weight_loss in the compose file must be a normal number"),
    ({"SPEEDTEST_ENABLED": "True", "SPEEDTEST_INTERVAL": "often"}, "SPEEDTEST_INTERVAL in the compose file must be a number"),
    ({"DNS_NAMESERVER_4_IP": "router"}, "DNS_NAMESERVER_4_IP in the compose file must be the DNS server's IP address"),
    ({"SITES": " , "}, "SITES in the compose file has no usable sites"),
])
def test_v1_setting_that_cannot_work(error, environ, expected):
    assert expected in error(environ=environ)


def test_v1_mistake_names_the_env_file(error):
    assert "threshold_jitter in .env must be a number" in error(env=edited(('threshold_jitter = "30"', 'threshold_jitter = "x"')))
