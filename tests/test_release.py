import re
from pathlib import Path

import pytest
import yaml

from tools.versions import names, newest

ROOT = Path(__file__).parent.parent
TAGS = ["v1.4.4", "v1.4.10", "v2.0.0-beta.1", "v2.0.0", "v2.1.0", "v2.2.0-beta.1", "something"]


def workflow(name):
    return yaml.safe_load((ROOT / ".github/workflows" / name).read_text(encoding="utf-8"))


def test_newest():
    assert newest(1, TAGS) == "v1.4.10"
    assert newest(2, TAGS) == "v2.1.0"
    assert newest(2, ["v1.4.4", "v2.0.0-beta.1"]) == "" # A beta isn't a release


@pytest.mark.parametrize("tag,expected", [
    ("v2.0.0-beta.2", ["2.0.0-beta.2"]),
    ("v2.1.1", ["2.1.1", "2"]),
    ("v2.10.0", ["2.10.0", "2"]),
    ("v2.0.1", ["2.0.1"]), # A late fix for an older version
])
def test_names(tag, expected):
    assert names(tag, TAGS) == expected
    assert names(tag, [*TAGS, tag]) == expected # GitHub already lists the new tag


@pytest.mark.parametrize("tag", ["v1.4.5", "v2", "v2.1", "v2.1.0-rc1", "v2.latest", "v3.0.0"])
def test_other_tags_are_refused(tag):
    with pytest.raises(SystemExit):
        names(tag, TAGS)


def test_a_release_needs_a_v2_tag_tests_and_approval():
    release = workflow("release.yml")
    assert release[True] == {"push": {"tags": ["v2.*"]}} # YAML reads "on" as True
    publish = release["jobs"]["publish"]
    assert publish["needs"] == "ci" and publish["environment"] == "release"
    assert publish["steps"][-1]["with"]["tags"] == "${{ steps.names.outputs.names }}"


def test_only_v1_is_rebuilt_as_latest():
    include = workflow("rebuild.yml")["jobs"]["rebuild"]["strategy"]["matrix"]["include"]
    assert {entry["major"]: entry["publish"] for entry in include} == {1: "latest", 2: "2"}
    for entry in include:
        assert (ROOT / entry["dockerfile"]).exists() and (ROOT / entry["check"]).exists()
        assert f"plaintextpackets/netprobe:{entry['test']}" in (ROOT / entry["check"]).read_text(encoding="utf-8")


def test_a_rebuild_is_tested_before_it_is_published():
    steps = workflow("rebuild.yml")["jobs"]["rebuild"]["steps"]
    test = next(n for n, step in enumerate(steps) if "matrix.check" in step.get("run", ""))
    login = next(n for n, step in enumerate(steps) if "login-action" in step.get("uses", ""))
    [push] = [n for n, step in enumerate(steps) if step.get("with", {}).get("push")]
    assert test < login < push


def test_actions_have_a_fixed_version():
    for path in (ROOT / ".github/workflows").iterdir():
        for action in re.findall(r"uses: (\S+)", path.read_text(encoding="utf-8")):
            assert action.startswith("./") or re.search(r"@[0-9a-f]{40}$", action), f"{action} in {path.name}"
