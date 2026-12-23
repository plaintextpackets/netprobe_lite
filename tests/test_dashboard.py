import json
import re

import pytest

from netprobe import ratings, stack
from netprobe.metrics import Collector
from netprobe.outages import CAUSES, Outage, Status
from netprobe.report import DAYS, Totals
from netprobe.speed_test import Result
from tests.test_metrics import HEALTHY, NOW, SPEED_TEST_ON, Fake, FakeSpeedTester, dns, site, web

def read(name):
    return json.loads((stack.SOURCE / "grafana/dashboards" / name).read_text(encoding="utf-8"))


DASHBOARD, REPORT = read("netprobe.json"), read("provider-report.json")
PANELS = [panel for top in DASHBOARD["panels"] for panel in (top, *top.get("panels", ()))]
PHONE_COLUMNS_WIDTH = 330 # Pixels that a table has on a small phone


def panel(title, panels=PANELS):
    return next(panel for panel in panels if panel["title"] == title)


def texts(options):
    return {value: result["text"] for value, result in options["options"].items()}


@pytest.mark.parametrize("panels,least", [(PANELS, 20), (REPORT["panels"], 12)])
def test_every_query_finds_something(panels, least):
    outages = Fake((Status("provider", NOW), (Outage(1, 20, "home"),), ()), added_up=(1000, {"home": Totals(1, 19, 19)}))
    pinger = Fake(HEALTHY, site("192.168.1.1"))
    speed_tester = FakeSpeedTester(report=(Result(NOW, 200e6, 100e6), False, 1, 0))
    collector = Collector(SPEED_TEST_ON, pinger, Fake(dns()), Fake([web("a", (5, True))]), outages, speed_tester)
    samples = [sample for family in collector.collect() for sample in family.samples]
    queries = [target["expr"] for panel in panels for target in panel.get("targets", ())]
    if panels is PANELS:
        queries += [annotation["expr"] for annotation in DASHBOARD["annotations"]["list"]]
    assert len(queries) > least
    for query in queries:
        for name, labels in re.findall(r"\b([A-Z][a-zA-Z]+_[A-Za-z_]+)(?:\{(.*?)\})?", query):
            wanted = re.findall(r'(\w+)(=~|!=|=)"(.*?)"', labels)
            matches = {"=": lambda a, b: a == b, "!=": lambda a, b: a != b, "=~": lambda a, b: re.fullmatch(b, a)}
            assert any(
                sample.name == name and all(matches[how](sample.labels[label], value) for label, how, value in wanted)
                for sample in samples
            ), query


def test_words_match_the_numbers():
    def words(title):
        [mapping] = panel(title)["fieldConfig"]["defaults"]["mappings"]
        return texts(mapping)
    status = {str(ratings.DOWN): "Down", str(ratings.POOR): "Poor", str(ratings.GOOD): "Good", str(ratings.NOT_MEASURED): "Works, ping is blocked"}
    assert words("Is my internet OK now?") == words("What happened?") == status
    assert words("Where is the problem?") == {
        str(ratings.PROBLEM): "Issue", str(ratings.SLOW): "Slow", str(ratings.FINE): "OK", str(ratings.UNKNOWN): "Can't tell", str(ratings.NOT_SET_UP): "Not set up",
    }
    assert words("What is it good enough for?") == {str(ratings.BAD): "Poor", str(ratings.FAIR): "Fair", str(ratings.WELL): "Good"}


def test_limits_in_the_help_text_are_the_real_ones():
    text = panel("What is it good enough for?")["description"]
    for name, (good, fair) in zip(("Video calls are", "Gaming is"), ratings.ACTIVITIES.values()):
        assert f"{name} good up to {good[0]}%" in text
        for limits in (good, fair):
            assert re.search(rf"up to {limits[0]}%[^.]*, {limits[1]} ms[^.]* and {limits[2]} ms", text)
    assert f"{ratings.GOOD_SCORE:.0%} or more" in panel("Is my internet OK now?")["description"]


def columns(title="Latest outages", panels=PANELS):
    return {
        override["matcher"]["options"]: {entry["id"]: entry["value"] for entry in override["properties"]}
        for override in panel(title, panels)["fieldConfig"]["overrides"]
    }


def test_every_cause_has_a_name():
    [mapping] = columns()["Likely cause"]["mappings"]
    assert set(texts(mapping)) == set(CAUSES)
    explained = set(re.findall(r"\*\*(.+?):\*\*", panel("What the causes mean", REPORT["panels"])["options"]["content"]))
    for title in ("Outages by likely cause", "Latest outages"):
        [mapping] = columns(title, REPORT["panels"])["Likely cause"]["mappings"]
        assert set(texts(mapping)) == set(CAUSES) and set(texts(mapping).values()) == explained


@pytest.mark.parametrize("title,panels", [("Latest outages", PANELS), *((title, REPORT["panels"]) for title in ("Latest outages", "Outages by likely cause", "Worst hours, outages left out"))])
def test_tables_fit_on_a_phone(title, panels):
    fixed = sum(column.get("custom.width", 0) for column in columns(title, panels).values())
    assert fixed + 95 <= PHONE_COLUMNS_WIDTH # Room for "Home network"


def test_current_numbers_are_never_old():
    for title in ("Is my internet OK now?", "Internet Quality Score", "Where is the problem?", "What is it good enough for?", "Latest outages", "Latest speed test"):
        assert all(target["instant"] for target in panel(title)["targets"])
    now = panel("Right now") # Over a longer time, Grafana's last point can be minutes old
    assert now["timeFrom"] == "1h" and {target["interval"] for target in now["targets"]} == {"15s"}
    assert now["options"]["reduceOptions"]["calcs"] == ["last"] # And not the last one that had a value


def test_report_covers_the_same_days_as_its_totals():
    assert REPORT["time"] == {"from": f"now-{DAYS}d", "to": "now"} and REPORT["timepicker"]["hidden"]


def test_hours_have_the_time_at_which_they_start():
    # Prometheus looks back from each point, so without an offset the hour from 20:00 would be shown as 21:00
    queries = [target["expr"] for panel in PANELS + REPORT["panels"] for target in panel.get("targets", ()) if "[1h" in target["expr"]]
    assert len(queries) == 7 and all("] offset -1h)" in query for query in queries)


def test_dashboards_link_to_each_other():
    assert DASHBOARD["links"][0]["url"].split("?")[0] == f"/d/{REPORT['uid']}"
    assert REPORT["links"][0]["url"] == f"/d/{DASHBOARD['uid']}"
