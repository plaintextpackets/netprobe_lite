"""Runs the real containers, takes the probe targets down and checks what gets reported.

Build the image first, then run this from anywhere:

    docker build -t plaintextpackets/netprobe:test .
    python tests/stack_check.py
"""
import re
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).parent.parent
COMPOSE = ["docker", "compose", "-p", "netprobe-test", "-f", "compose.yml", "-f", "tests/compose.stack.yml"]
APP = ["netprobe", "speedtest", "presentation"]
TARGETS = ["target-a", "target-b", "target-c"]
FETCH = "import urllib.request as u; print(u.urlopen('http://localhost:5000', timeout=10).read().decode())"


def compose(*args, check=True):
    result = subprocess.run([*COMPOSE, *args], cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
    if check and result.returncode:
        raise RuntimeError(f"docker compose {' '.join(args)} failed:\n{result.stderr}")
    return result.stdout


def metrics():
    output = compose("exec", "-T", "presentation", "python3", "-c", FETCH, check=False)
    return {name: float(value) for name, value in re.findall(r"^((?:Network|DNS|Health)_Stats\S*) (\S+)$", output, re.M)}


def loss(target):
    return f'Network_Stats{{target="{target}",type="loss"}}'


def wait_for(description, condition, timeout=45):
    deadline = time.time() + timeout
    while time.time() < deadline:
        current = metrics()
        if current and condition(current):
            print(f"PASS  {description} (score {current.get('Health_Stats', 0) * 100:.1f}%)", flush=True)
            return
        time.sleep(1)
    raise AssertionError(f"{description}. Last metrics: {current}")


def restarts(service):
    container = compose("ps", "-a", "-q", service).strip()
    return int(subprocess.check_output(["docker", "inspect", "-f", "{{.RestartCount}}", container], text=True))


def main():
    compose("down", "-v", "--timeout", "1")
    try:
        # Presentation has to cope with Redis not being there yet
        compose("up", "-d", "--no-deps", "presentation")
        time.sleep(5)
        compose("up", "-d", "redis", *APP, *TARGETS)

        wait_for("Healthy targets score well", lambda m: m.get(loss("all")) == 0 and m["Health_Stats"] > .9 and all(m.get(loss(t)) == 0 for t in TARGETS))

        compose("stop", "--timeout", "1", "target-c")
        wait_for("One target down is reported but not scored", lambda m: m.get(loss("target-c")) == 100 and m[loss("all")] == 0 and m["Health_Stats"] > .9)

        compose("stop", "--timeout", "1", "target-a", "target-b")
        wait_for("All targets down scores zero", lambda m: m.get(loss("all")) == 100 and m["Health_Stats"] == 0)

        for _ in range(15):
            assert "Health_Stats" in metrics(), "Metrics disappeared during the outage"
            time.sleep(1)
        print("PASS  No gaps while the outage lasts")

        compose("start", *TARGETS)
        wait_for("Recovers after the outage", lambda m: m.get(loss("all")) == 0 and m["Health_Stats"] > .9)

        for service in APP:
            assert restarts(service) == 0, f"{service} restarted"
        print("PASS  No container restarted, including the disabled speedtest")
    except Exception:
        print(compose("logs", "--tail", "40", *APP, check=False))
        raise
    finally:
        compose("down", "-v", "--timeout", "1", check=False)


if __name__ == "__main__":
    sys.exit(main())
