"""Installs v1 like a user did in 2024, upgrades it to v2 as docs/upgrade-to-v2.md says, and goes back again.

Build the image first, then run this from anywhere. It takes v1's files from its tag, and downloads the v1 image if needed:

    docker build -t plaintextpackets/netprobe:test .
    python tests/upgrade_check.py
"""
import io
import json
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path

from stack_check import QUERY, ROOT, Stack, loss, wait_for

V1 = "v1.4.4"
V1_SERVICES = {"redis", "netprobe", "speedtest", "presentation", "prometheus", "grafana"}
V2_SERVICES = {"netprobe", "prometheus", "grafana"}
TARGETS = {"target-a", "target-b", "target-c"}
PASSWORD = "changed-in-v1"
ASK = """
import base64, sys, urllib.error, urllib.request as u
method, url, user, body = sys.argv[1:]
request = u.Request(url, body.encode() or None, {"Content-Type": "application/json"}, method=method)
if user:
    request.add_header("Authorization", "Basic " + base64.b64encode(user.encode()).decode())
print(u.urlopen(request, timeout=10).read().decode())
"""
OWN_DASHBOARD = {"uid": "mine", "title": "Made by the user", "panels": [], "schemaVersion": 39}
EDITS = { # What people change in .env, and what makes the check quicker
    'SITES="google.com,facebook.com,twitter.com,youtube.com,amazon.com"': 'SITES="target-a,target-b,target-c"',
    'DNS_TEST_SITE="google.com"': 'DNS_TEST_SITE="target-a"',
    'DNS_NAMESERVER_1="Google_DNS"': 'DNS_NAMESERVER_1="Named_by_user"',
    '_IP="8.8.8.8"': '_IP="127.0.0.11"',
    '_IP="9.9.9.9"': '_IP="127.0.0.11"',
    '_IP="1.1.1.1"': '_IP="127.0.0.11"',
    'PROBE_INTERVAL="30"': 'PROBE_INTERVAL="1"',
    'PROBE_COUNT="50"': 'PROBE_COUNT="5"',
}


def git(*args):
    return subprocess.run(["git", "-c", "core.autocrlf=false", *args], cwd=ROOT, check=True, stdout=subprocess.PIPE).stdout


class Install(Stack):
    def __init__(self, folder):
        super().__init__(folder)
        self.password = "admin"

    def use(self, version):
        """Puts that version's compose.yml in the folder."""
        if version == 2:
            shutil.copy(ROOT / "compose.yml", self.folder / "compose.yml")
        else:
            (self.folder / "compose.yml").write_bytes(git("show", f"{V1}:compose.yml"))
        self.command[-1] = str(ROOT / ("tests/compose.stack.yml" if version == 2 else "tests/compose.upgrade.v1.yml"))

    def ask(self, url, method="GET", body=None):
        user = f"admin:{self.password}" if "grafana" in url else ""
        output = self.compose("exec", "-T", "netprobe", "python3", "-c", ASK, method, url, user, json.dumps(body) if body else "", check=False)
        try:
            return json.loads(output)
        except ValueError: # Not started yet, or refused
            return None

    def score_at(self, moment):
        """The scores that Prometheus had at a moment. There must be exactly one, as a second one means that the labels changed."""
        answer = self.ask(f"http://prometheus:9090/api/v1/{QUERY}Health_Stats&time={moment}")
        return answer and [float(result["value"][1]) for result in answer["data"]["result"]]

    def running(self):
        return set(self.compose("ps", "--services", "--status", "running").split()) - TARGETS

    def containers(self):
        """All that are left, also those that aren't in the current compose file."""
        lines = self.compose("ps", "-a", "--orphans", "--format", "{{.Service}}").split()
        return set(lines) - TARGETS


def install_v1(stack):
    with tarfile.open(fileobj=io.BytesIO(git("archive", V1))) as files:
        files.extractall(stack.folder, filter="data")
    env = (stack.folder / ".env").read_text(encoding="utf-8")
    for old, new in EDITS.items():
        assert old in env, old
        env = env.replace(old, new)
    (stack.folder / ".env").write_text(env, encoding="utf-8", newline="\n")
    prometheus = stack.folder / "config/prometheus/prometheus.yml"
    prometheus.write_text(prometheus.read_text(encoding="utf-8").replace("30s", "2s").replace("25s", "2s"), encoding="utf-8")

    stack.use(1)
    stack.compose("up", "-d")
    wait_for("v1 runs", stack.running, lambda services: services == V1_SERVICES)
    wait_for("v1 has a score", lambda: stack.score_at(time.time()), lambda scores: scores[0] > .9, 90)
    wait_for("v1's Grafana runs", lambda: stack.ask("http://grafana:3000/api/dashboards/uid/app"), lambda d: d["dashboard"]["panels"], 90)
    assert stack.ask("http://grafana:3000/api/user/password", "PUT", {"oldPassword": "admin", "newPassword": PASSWORD, "confirmNew": PASSWORD})
    stack.password = PASSWORD
    assert stack.ask("http://grafana:3000/api/dashboards/db", "POST", {"dashboard": OWN_DASHBOARD})
    time.sleep(5)


def check_kept(stack, moments):
    for name, moment in moments.items():
        wait_for(f"The history from {name} is still there", lambda: stack.score_at(moment), lambda scores: len(scores) == 1)
    wait_for("The changed password works", lambda: stack.ask("http://grafana:3000/api/user"), lambda user: user["login"] == "admin", 90)
    wait_for("The user's own dashboard is still there", lambda: stack.ask("http://grafana:3000/api/dashboards/uid/mine"), lambda d: d["dashboard"]["title"] == OWN_DASHBOARD["title"])


def start_v2(stack):
    stack.use(2)
    stack.compose("up", "-d", "--remove-orphans")
    wait_for("v2 runs", stack.running, lambda services: services == V2_SERVICES)
    assert stack.containers() == V2_SERVICES, f"Containers of v1 are left: {stack.containers()}"
    print("PASS  Nothing of v1 is left running", flush=True)


def titles(answer):
    return {panel.get("title") for panel in answer["dashboard"]["panels"]}


def check(stack):
    install_v1(stack)
    moments = {"v1": time.time()}

    stack.compose("down", "--timeout", "1")
    start_v2(stack)
    wait_for("v2 uses the old settings", stack.metrics, lambda m: m.get(loss("target-c")) == 0 and 'DNS_Stats{server="Named_by_user"}' in m and m["Health_Stats"] > .9)
    assert "Using the settings from .env" in stack.compose("logs", "netprobe")
    check_kept(stack, moments)
    wait_for("v2 continues the same history", lambda: stack.score_at(time.time()), lambda scores: len(scores) == 1 and scores[0] > .9)
    wait_for("Grafana shows the new dashboard", lambda: stack.ask("http://grafana:3000/api/dashboards/uid/app"), lambda d: "Is my internet OK now?" in titles(d))
    moments["v2"] = time.time()

    stack.compose("down", "--timeout", "1")
    stack.use(1)
    stack.compose("up", "-d", "--remove-orphans")
    wait_for("v1 runs again after going back", stack.running, lambda services: services == V1_SERVICES)
    wait_for("v1 has a score again", lambda: stack.score_at(time.time()), lambda scores: len(scores) == 1 and scores[0] > .9, 90)
    check_kept(stack, moments)
    wait_for("Grafana shows the old dashboard", lambda: stack.ask("http://grafana:3000/api/dashboards/uid/app"), lambda d: "Is my internet OK now?" not in titles(d))

    start_v2(stack) # By someone who forgot to stop v1 first
    check_kept(stack, moments)


def remove(stack):
    for version in (1, 2): # Each has volumes or networks that the other doesn't know
        stack.use(version)
        stack.compose("down", "-v", "--remove-orphans", "--timeout", "1", check=False)


def main():
    if not git("tag", "--list", V1): # GitHub's copy has no tags
        git("fetch", "--quiet", "--depth", "1", "origin", f"refs/tags/{V1}:refs/tags/{V1}")
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        stack = Install(Path(folder).resolve())
        remove(stack)
        try:
            check(stack)
        except Exception:
            print(stack.compose("ps", "-a", check=False), stack.compose("logs", "--tail", "30", check=False))
            raise
        finally:
            remove(stack)


if __name__ == "__main__":
    sys.exit(main())
