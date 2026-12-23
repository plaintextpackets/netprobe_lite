import json
import re

from netprobe import ratings, stack
from netprobe.metrics import Collector
from netprobe.outages import CAUSES, Outage, Status
from netprobe.settings import DEFAULTS
from tests.test_v2_metrics import HEALTHY, NOW, Fake, dns, site, web

DASHBOARD = json.loads((stack.SOURCE / "grafana/dashboards/netprobe.json").read_text(encoding="utf-8"))
PANELS = [panel for top in DASHBOARD["panels"] for panel in (top, *top.get("panels", ()))]
PHONE_COLUMNS_WIDTH = 330 # Pixels that a table has on a small phone


def panel(title):
    return next(panel for panel in PANELS if panel["title"] == title)


def texts(options):
    return {value: result["text"] for value, result in options["options"].items()}


def test_every_query_finds_something():
    outages = Fake((Status("provider", NOW), (Outage(1, 20, "home"),), ()))
    pinger = Fake(HEALTHY, site("192.168.1.1"))
    collector = Collector(DEFAULTS, pinger, Fake(dns()), Fake([web("a", (5, True))]), outages)
    samples = [sample for family in collector.collect() for sample in family.samples]
    queries = [target["expr"] for panel in PANELS for target in panel.get("targets", ())]
    assert len(queries) > 20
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


def columns():
    return {
        override["matcher"]["options"]: {entry["id"]: entry["value"] for entry in override["properties"]}
        for override in panel("Latest outages")["fieldConfig"]["overrides"]
    }


def test_every_cause_has_a_name():
    [mapping] = columns()["Likely cause"]["mappings"]
    assert set(texts(mapping)) == set(CAUSES)


def test_outages_fit_on_a_phone():
    fixed = sum(column.get("custom.width", 0) for column in columns().values())
    assert fixed + 95 <= PHONE_COLUMNS_WIDTH # Room for "Home network"


def test_current_numbers_are_never_old():
    for title in ("Is my internet OK now?", "Internet Quality Score", "Where is the problem?", "What is it good enough for?", "Latest outages"):
        assert all(target["instant"] for target in panel(title)["targets"])
    now = panel("Right now") # Over a longer time, Grafana's last point can be minutes old
    assert now["timeFrom"] == "1h" and {target["interval"] for target in now["targets"]} == {"15s"}
    assert now["options"]["reduceOptions"]["calcs"] == ["last"] # And not the last one that had a value
