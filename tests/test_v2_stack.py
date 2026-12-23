import json
import os
import re
import stat
import sys

import pytest
import yaml

from netprobe import stack
from netprobe.metrics import PORT
from netprobe.settings import V1_SETTINGS
from tests.conftest import ROOT

COMPOSE = yaml.safe_load((ROOT / "compose.v2.yml").read_text(encoding="utf-8"))
SERVICES = COMPOSE["services"]
V1 = yaml.safe_load((ROOT / "compose.yml").read_text(encoding="utf-8"))


def read_yaml(path):
    return yaml.safe_load((stack.SOURCE / path).read_text(encoding="utf-8"))


def test_writes_every_file(tmp_path):
    assert stack.write_files(tmp_path)
    written = {path.relative_to(tmp_path).as_posix() for path in tmp_path.rglob("*") if path.is_file()}
    assert written == {
        "prometheus/prometheus.yml",
        "grafana/provisioning/datasources/netprobe.yml",
        "grafana/provisioning/dashboards/netprobe.yml",
        "grafana/dashboards/netprobe.json",
        "grafana/dashboards/provider-report.json",
    }
    assert (tmp_path / "grafana/provisioning/alerting").is_dir() and (tmp_path / "grafana/provisioning/plugins").is_dir()
    for name in written:
        assert (tmp_path / name).read_bytes() == (stack.SOURCE / name).read_bytes()


def test_replaces_only_files_that_changed(tmp_path):
    stack.write_files(tmp_path)
    changed, same = tmp_path / "prometheus/prometheus.yml", tmp_path / "grafana/dashboards/netprobe.json"
    changed.write_text("from an older version")
    os.utime(same, (1000, 1000))
    assert stack.write_files(tmp_path)
    assert changed.read_bytes() == (stack.SOURCE / "prometheus/prometheus.yml").read_bytes()
    assert same.stat().st_mtime == 1000


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no such permissions")
def test_other_users_can_read_the_files(tmp_path):
    before = os.umask(0o077)
    try:
        stack.write_files(tmp_path)
    finally:
        os.umask(before)
    for path in tmp_path.rglob("*"):
        assert stat.S_IMODE(path.stat().st_mode) == (0o755 if path.is_dir() else 0o644)


def test_without_the_volume_nothing_is_written(tmp_path):
    assert stack.write_files(tmp_path / "missing")
    assert not (tmp_path / "missing").exists()


def test_files_that_cannot_be_written_are_logged(tmp_path, caplog):
    (tmp_path / "prometheus").write_text("in the way")
    assert not stack.write_files(tmp_path)
    assert "can't be written" in caplog.text


def test_ready(tmp_path):
    path = tmp_path / "ready"
    stack.set_ready(False, path)
    stack.set_ready(True, path)
    assert path.exists()
    stack.set_ready(False, path)
    assert not path.exists()


def test_v2_files_agree_with_each_other():
    dockerfile = (ROOT / "Dockerfile.v2").read_text(encoding="utf-8")
    assert f'"{stack.READY}"' in dockerfile
    for service in SERVICES.values():
        assert any(volume.split(":")[:2] == ["settings", stack.FOLDER] for volume in service["volumes"])
    assert f"--config.file={stack.FOLDER}/prometheus/prometheus.yml" in SERVICES["prometheus"]["command"]
    assert SERVICES["grafana"]["environment"]["GF_PATHS_PROVISIONING"] == f"{stack.FOLDER}/grafana/provisioning"
    [provider] = read_yaml("grafana/provisioning/dashboards/netprobe.yml")["providers"]
    assert provider["options"]["path"] == f"{stack.FOLDER}/grafana/dashboards"
    [source] = read_yaml("grafana/provisioning/datasources/netprobe.yml")["datasources"]
    assert source["url"] == "http://prometheus:9090" and "prometheus" in SERVICES
    uids = {}
    for path in (stack.SOURCE / "grafana/dashboards").iterdir():
        dashboard = path.read_text(encoding="utf-8")
        assert set(re.findall(r'"type": "prometheus",\s+"uid": "(.+?)"', dashboard)) == {"${datasource}"} # A fixed one fails in someone's own Grafana
        [variable] = json.loads(dashboard)["templating"]["list"]
        assert (variable["name"], variable["query"], variable["current"]["value"]) == ("datasource", "prometheus", source["uid"])
        uids[path.name] = json.loads(dashboard)["uid"]
    assert uids == {"netprobe.json": "app", "provider-report.json": "provider-report"} # Part of the addresses people have bookmarked


def test_history_and_logins_survive_an_upgrade():
    assert COMPOSE["name"] == V1["name"]
    assert set(V1["volumes"]) <= set(COMPOSE["volumes"])
    for service, volume in (("prometheus", "prometheus_data:/prometheus"), ("grafana", "grafana_data:/var/lib/grafana")):
        assert volume in SERVICES[service]["volumes"]
    [old], [new] = read_v1_prometheus()["scrape_configs"], read_yaml("prometheus/prometheus.yml")["scrape_configs"]
    assert new["job_name"] == old["job_name"]
    [old], [new] = old["static_configs"], new["static_configs"]
    assert new["labels"] == {"instance": old["targets"][0], **old["labels"]}
    assert new["targets"] == [f"netprobe:{PORT}"] and "netprobe" in SERVICES


def read_v1_prometheus():
    return yaml.safe_load((ROOT / "config/prometheus/prometheus.yml").read_text(encoding="utf-8"))


def test_compose_file_never_uses_the_v1_image():
    assert SERVICES["netprobe"]["image"] == "plaintextpackets/netprobe:2"


def test_example_environment_in_the_compose_file_is_valid():
    text = (ROOT / "compose.v2.yml").read_text(encoding="utf-8")
    lines = [line.replace("# ", "", 1) for line in text.splitlines() if re.match(r"    # (environment:|  \w+: )", line)]
    example = yaml.safe_load("\n".join(lines))["environment"]
    assert example and set(example) <= set(V1_SETTINGS)


def test_v2_requirements_match_v1():
    v1, v2 = ((ROOT / name).read_text().split() for name in ("requirements.txt", "requirements-v2.txt"))
    assert set(v2) <= set(v1)
