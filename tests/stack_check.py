"""Installs v2 like a user would, takes the sites down and checks what gets reported.

Build the image first, then run this from anywhere:

    docker build -t plaintextpackets/netprobe:test .
    python tests/stack_check.py
"""
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).parent.parent
SERVICES = ["netprobe", "prometheus", "grafana"]
TARGETS = ["target-a", "target-b", "target-c"]
CONFIG = """
sites: [target-a, target-b, target-c]
dns:
  my_server: {address: 127.0.0.11}
  servers: []
  test_site: target-a
"""
FETCH = """
import base64, sys, urllib.request as u
request = u.Request(sys.argv[1], headers={"Authorization": "Basic " + base64.b64encode(b"admin:admin").decode()} if "grafana" in sys.argv[1] else {})
print(u.urlopen(request, timeout=10).read().decode())
"""
SPEED_TEST = """
from netprobe.speed_test import Failed, measure
try:
    print(measure())
except Failed as error:
    print("Failed:", error)
"""
QUERY = "query?query="


class Stack:
    def __init__(self, folder):
        self.folder = folder # Only has what a user's folder has
        self.command = [
            "docker", "compose", "-p", "netprobe-test", "--project-directory", str(folder),
            "-f", str(folder / "compose.yml"), "-f", str(ROOT / "tests/compose.stack.yml"),
        ]

    def compose(self, *args, check=True):
        result = subprocess.run([*self.command, *args], cwd=self.folder, capture_output=True, text=True, encoding="utf-8")
        if check and result.returncode:
            raise RuntimeError(f"docker compose {' '.join(args)} failed:\n{result.stderr}")
        return result.stdout

    def fetch(self, url):
        return self.compose("exec", "-T", "netprobe", "python", "-c", FETCH, url, check=False)

    def fetch_json(self, url):
        try:
            return json.loads(self.fetch(url))
        except ValueError: # Not started yet
            return None

    def metrics(self):
        output = self.fetch("http://localhost:5000/metrics")
        return {name: float(value) for name, value in re.findall(r"^([A-Z]\w+(?:\{.*\})?) (\S+)$", output, re.M)}

    def outages(self):
        text = self.compose("exec", "-T", "netprobe", "cat", "/data/outages.json", check=False)
        return json.loads(text)["outages"] if text else []

    def inspect(self, service, value):
        container = self.compose("ps", "-a", "-q", service).strip()
        return subprocess.check_output(["docker", "inspect", "-f", value, container], text=True).strip()


def loss(target):
    return f'Network_Stats{{target="{target}",type="loss"}}'


def cause(name):
    return f'Outage_Cause{{cause="{name}"}}'


def wait_for(description, read, condition, timeout=45):
    deadline = time.time() + timeout
    while True:
        current = read()
        if current and condition(current):
            print(f"PASS  {description}", flush=True)
            return
        if time.time() > deadline:
            raise AssertionError(f"{description}. Last result: {current}")
        time.sleep(1)


def check(stack):
    stack.compose("up", "-d")

    wait_for("Healthy sites score well", stack.metrics, lambda m: m.get(loss("all")) == 0 and m["Health_Stats"] > .9 and m["Internet_Up"] == 1)

    def has_v1_labels(answer):
        labels = {"job": "prometheus", "instance": "presentation:5000", "group": "Home network"}
        return any(labels.items() <= result["metric"].items() for result in answer["data"]["result"])
    wait_for("Prometheus has the score, with the labels from v1", lambda: stack.fetch_json(f"http://prometheus:9090/api/v1/{QUERY}Health_Stats"), has_v1_labels)
    wait_for("Grafana has the dashboard", lambda: stack.fetch_json("http://grafana:3000/api/dashboards/uid/app"), lambda d: d["dashboard"]["title"] == "Netprobe")
    wait_for("Grafana has the provider report", lambda: stack.fetch_json("http://grafana:3000/api/dashboards/uid/provider-report"), lambda d: d["dashboard"]["panels"])
    wait_for(
        "The dashboard can get the score",
        lambda: stack.fetch_json(f"http://grafana:3000/api/datasources/proxy/uid/PBFA97CFB590B2093/api/v1/{QUERY}Health_Stats"),
        lambda answer: answer["data"]["result"],
    )

    result = stack.compose("exec", "-T", "netprobe", "python", "-c", SPEED_TEST)
    assert result.startswith("Failed:") and "librespeed.org" in result, f"The speed test should look for a server and fail: {result}"
    assert "Lesser" in stack.compose("exec", "-T", "netprobe", "sh", "-c", "cd /opt/librespeed && head -5 LICENSE && test -s GPL-3 && test -s SOURCE.txt").title()
    print("PASS  The speed test program starts, and fails cleanly without internet", flush=True)

    stack.compose("stop", "--timeout", "1", "target-c")
    wait_for(
        "One site down is reported but not scored", stack.metrics,
        lambda m: m.get('Site_Up{target="target-c"}') == 0 and m[loss("all")] == 0 and m["Health_Stats"] > .9 and m["Internet_Up"] == 1,
    )

    stack.compose("stop", "--timeout", "1", "target-a", "target-b")
    wait_for("All sites down scores zero", stack.metrics, lambda m: m.get(loss("all")) == 100 and m["Health_Stats"] == 0)
    wait_for("The connection is the likely cause", stack.metrics, lambda m: m["Internet_Up"] == 0 and m[cause("connection")] == 1)
    for _ in range(10):
        assert stack.metrics().get("Health_Stats") == 0, "The score disappeared or changed during the outage"
        time.sleep(1)
    print("PASS  No gaps while the outage lasts", flush=True)

    stack.compose("start", *TARGETS)
    wait_for("The outage ends", stack.metrics, lambda m: m["Internet_Up"] == 1)
    wait_for("The outage is in the list", stack.outages, lambda outages: [o["cause"] for o in outages] == ["connection"] and outages[0]["end"])

    wait_for("The outage is in the totals of the report", stack.metrics, lambda m: m['Report_Outages{cause="connection"}'] == 1 and m['Report_Time_Down{cause="connection"}'] >= 10)

    for service in SERVICES:
        assert stack.inspect(service, "{{.RestartCount}}") == "0", f"{service} restarted"
    print("PASS  No container restarted", flush=True)

    before = stack.outages()
    stack.compose("up", "-d", "--force-recreate", "--no-deps", "netprobe") # What an update does
    wait_for("Works again after an update", stack.metrics, lambda m: m.get(loss("all")) == 0 and m["Health_Stats"] > .9)
    assert stack.outages()[:1] == before, "The list of outages was lost in an update"
    print("PASS  The list of outages survives an update", flush=True)


def main():
    with tempfile.TemporaryDirectory() as folder:
        folder = Path(folder).resolve()
        shutil.copy(ROOT / "compose.yml", folder / "compose.yml")
        (folder / "config.yml").write_text(CONFIG, encoding="utf-8")
        stack = Stack(folder)
        stack.compose("down", "-v", "--timeout", "1")
        try:
            check(stack)
        except Exception:
            print(stack.compose("ps", "-a", check=False), stack.compose("logs", "--tail", "40", *SERVICES, check=False))
            raise
        finally:
            stack.compose("down", "-v", "--timeout", "1", check=False)


if __name__ == "__main__":
    sys.exit(main())
