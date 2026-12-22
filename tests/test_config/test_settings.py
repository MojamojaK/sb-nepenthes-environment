import copy
import datetime
import json

import pytest

from config import desired_states, settings
from config.settings import Settings, SettingsError, factory_default
from evaluators.cooler_heater import ext_fan_state, uv_time_based_on

DAY = datetime.datetime(2026, 12, 19)
MINUTES = [DAY + datetime.timedelta(minutes=m) for m in range(24 * 60)]


@pytest.fixture(autouse=True)
def _restore_active():
    before = settings._active
    yield
    settings._active = before


def until(now, **ahead):
    return (now + datetime.timedelta(**ahead)).astimezone().isoformat()


def with_override(now, **override):
    doc = factory_default()
    doc["overrides"] = [{"id": "a", "until": until(now, hours=1), **override}]
    return Settings(doc)


class TestSameDecisions:
    """The factory document, sent through JSON, has to decide exactly what the code did before settings existed."""

    def setup_method(self):
        settings.apply(json.loads(json.dumps(factory_default())), 1)

    @pytest.mark.parametrize("alias", list(desired_states.desired_temperature_map))
    def test_temperature_every_minute(self, alias):
        for now in MINUTES:
            assert settings.active().temperature(alias, now) == desired_states.desired_temperature(alias, now)

    def test_humidity_every_minute(self):
        for now in MINUTES:
            assert settings.active().humidity(now) == desired_states.desired_min_humidity(now)

    def test_uv_every_minute(self):
        for now in MINUTES:
            h, m = now.hour, now.minute
            assert uv_time_based_on("N. UV", now) == (h >= 6 and (h < 13 or (h == 13 and m < 15)))

    def test_ext_fan_every_minute(self):
        def original(now, values):
            if now.hour == 4:
                return now.minute >= 50
            if now.hour == 13:
                return now.minute >= 30
            if now.hour == 15:
                return True
            return values["Temperature"] <= -1.0 and values["Humidity"] <= -10

        for values in ({"Temperature": 0, "Humidity": 0}, {"Temperature": -1.0, "Humidity": -10}, {"Temperature": -2, "Humidity": 0}):
            for now in MINUTES:
                assert ext_fan_state(now, values, settings.active().ext_fan) == original(now, values)


class TestChecks:
    @pytest.mark.parametrize("path,value,field", [
        (["schema"], 2, "schema"),
        (["temperature", "N. Meter 1"], [], "temperature.N. Meter 1"),
        (["temperature", "N. Meter 1"], [["06:00", 20]], "temperature.N. Meter 1"),  # one point can't be interpolated
        (["temperature", "N. Meter 1"], [["06:00", 45], ["07:00", 20]], "temperature.N. Meter 1[0]"),
        (["temperature", "N. Meter 1"], [["06:00", float("nan")], ["07:00", 20]], "temperature.N. Meter 1[0]"),
        (["temperature", "N. Meter 1"], [["06:00", True], ["07:00", 20]], "temperature.N. Meter 1[0]"),
        (["temperature", "N. Meter 1"], [["06:00", 20], ["06:00", 21]], "temperature.N. Meter 1[1]"),
        (["temperature", "N. Meter 1"], [["6:00", 20], ["07:00", 20]], "temperature.N. Meter 1[0]"),
        (["temperature", "N. Meter 3"], [["06:00", 20]], "temperature"),
        (["humidity"], [["24:00", 80], ["07:00", 20]], "humidity[0]"),
        (["cooler", "secondary"], 1, "cooler.secondary"),
        (["heater", "N. Heater"], 0.0, "heater.N. Heater"),
        (["uv", "to"], "05:00", "uv.to"),
        (["extfan", "windows"], [{"from": "04:00", "to": "05:00", "on": True}, {"from": "04:30", "to": "06:00", "on": True}], "extfan.windows[1]"),
        (["overrides"], [{"id": "a", "type": "plug", "target": "N. Fan", "on": True, "until": "2026-12-19T00:00:00Z"}], "overrides[0].target"),
        (["overrides"], [{"id": "a", "type": "plug", "target": "N. Pump", "on": True, "until": "2026-12-19T00:00:00"}], "overrides[0].until"),
        (["overrides"], [{"id": "a", "type": "shift", "target": "temperature", "delta": 9, "until": "2026-12-19T00:00:00Z"}], "overrides[0].delta"),
        (["maintenance_until"], 5, "maintenance_until"),
        (["extra"], 1, "settings"),
    ])
    def test_refused_with_the_field(self, path, value, field):
        doc = copy.deepcopy(factory_default())
        target = doc
        for key in path[:-1]:
            target = target[key]
        target[path[-1]] = value
        before = settings.active()
        with pytest.raises(SettingsError) as e:
            settings.apply(doc, 5)
        assert str(e.value).startswith(field + ":")
        assert settings.active() is before

    @pytest.mark.parametrize("doc", [None, [], "x", {}, 3])
    def test_not_a_document(self, doc):
        with pytest.raises(SettingsError):
            Settings(doc)


class TestOverrides:
    now = datetime.datetime(2026, 12, 19, 10, 0)

    def test_plug_until_it_ends(self):
        s = with_override(self.now, type="plug", target="N. Fogger", on=False)
        assert s.plug_override("N. Fogger", self.now) is False
        assert s.plug_override("N. Pump", self.now) is None
        assert s.plug_override("N. Fogger", self.now + datetime.timedelta(hours=1)) is None

    def test_thaw_until_it_ends(self):
        s = with_override(self.now, type="thaw", target="cooling")
        assert s.thaw_forced(self.now)
        assert not s.thaw_forced(self.now + datetime.timedelta(hours=1))
        assert not Settings(factory_default()).thaw_forced(self.now)
        doc = factory_default()
        doc["overrides"] = [{"id": "a", "type": "thaw", "target": "cooling", "until": until(self.now, days=30)}]
        assert not Settings(doc).thaw_forced(self.now)

    @pytest.mark.parametrize("change,message", [
        ({}, None),
        ({"target": "pump"}, "overrides[0].target: must be cooling"),
        ({"on": True}, "overrides[0]: must have exactly id, target, type, until"),
        ({"until": None}, "overrides[0]: must have exactly id, target, type, until"),
        ({"until": "2026-12-22T09:00:00"}, "overrides[0].until: must have an offset"),
        ({"type": "melt"}, "overrides[0].type: must be plug, shift or thaw"),
    ])
    def test_thaw_rules_shared_with_the_server(self, change, message):
        thaw = {"id": "t1", "type": "thaw", "target": "cooling", "until": "2026-12-22T09:00:00Z", **change}
        doc = factory_default()
        doc["overrides"] = [{k: v for k, v in thaw.items() if v is not None}]
        if message is None:
            Settings(doc)
            return
        with pytest.raises(SettingsError) as e:
            Settings(doc)
        assert str(e.value) == message

    def test_an_end_too_far_ahead_is_ignored(self):
        doc = factory_default()
        doc["overrides"] = [{"id": "a", "type": "plug", "target": "N. Heater", "on": True, "until": until(self.now, days=30)}]
        doc["maintenance_until"] = until(self.now, days=30)
        assert Settings(doc).plug_override("N. Heater", self.now) is None
        assert not Settings(doc).in_maintenance(self.now)

    def test_shift_stays_in_the_safe_range(self):
        s = with_override(self.now, type="shift", target="temperature", delta=2)
        assert s.temperature("N. Meter 1", self.now) == 25.0
        doc = factory_default()
        doc["temperature"]["N. Meter 1"] = [["00:00", 29], ["12:00", 29]]
        doc["overrides"] = [{"id": "a", "type": "shift", "target": "temperature", "delta": 5, "until": until(self.now, hours=1)}]
        assert Settings(doc).temperature("N. Meter 1", self.now) == 30.0

    def test_maintenance(self):
        doc = factory_default()
        doc["maintenance_until"] = until(self.now, hours=2)
        assert Settings(doc).in_maintenance(self.now)
        assert not Settings(doc).in_maintenance(self.now + datetime.timedelta(hours=2))


class TestSavedCopy:
    def test_round_trip(self, tmp_path):
        path = str(tmp_path / "settings.json")
        doc = factory_default()
        doc["uv"]["to"] = "14:00"
        settings.save(doc, 7, path)
        assert settings.load_saved(path).version == 7
        assert settings.active().uv_on(datetime.datetime(2026, 12, 19, 13, 30))

    @pytest.mark.parametrize("text", ["", "{", "[]", '{"version": 1}', '{"version": 1, "settings": {}}'])
    def test_a_damaged_copy_changes_nothing(self, tmp_path, text):
        path = tmp_path / "settings.json"
        path.write_text(text)
        before = settings.active()
        assert settings.load_saved(str(path)) is before
        assert settings.maintenance_now(path=str(path)) is False

    def test_no_copy(self, tmp_path):
        assert settings.maintenance_now(path=str(tmp_path / "none.json")) is False

    def test_maintenance_from_the_card(self, tmp_path):
        path = str(tmp_path / "settings.json")
        doc = factory_default()
        doc["maintenance_until"] = until(datetime.datetime.now(), hours=1)
        settings.save(doc, 1, path)
        assert settings.maintenance_now(path=path) is True


def _plug(**change):
    return {"id": "a", "type": "plug", "target": "N. Pump", "on": True, "until": "2026-12-19T12:00:00+09:00", **change}


_WINDOW = {"from": "01:00", "to": "02:00", "on": True}


@pytest.mark.parametrize("path,value,field", [
    (("temperature", "N. Meter 1"), [["00:00"], ["12:00", 20]], "temperature.N. Meter 1[0]"),
    (("overrides",), ["x"], "overrides[0]"),
    (("overrides",), [_plug(on=1)], "overrides[0].on"),
    (("overrides",), [_plug(id="")], "overrides[0].id"),
    (("overrides",), [_plug(type="other")], "overrides[0].type"),
    (("overrides",), [{"id": "a", "type": "shift", "target": "uv", "delta": 1, "until": "2026-12-19T12:00:00Z"}],
     "overrides[0].target"),
    (("overrides",), [_plug()] * 21, "overrides"),
    (("extfan", "windows"), [_WINDOW] * 25, "extfan.windows"),
    (("extfan", "windows"), [{**_WINDOW, "to": "01:00"}], "extfan.windows[0].to"),
    (("extfan", "windows"), [{**_WINDOW, "on": "yes"}], "extfan.windows[0].on"),
])
def test_refusals_name_the_field(path, value, field):
    doc = factory_default()
    part = doc
    for key in path[:-1]:
        part = part[key]
    part[path[-1]] = value
    with pytest.raises(SettingsError) as e:
        Settings(doc)
    assert str(e.value).startswith(field + ":")


def test_ends_must_be_within_a_day():
    now = datetime.datetime.now()
    doc = settings.factory_default()
    doc["maintenance_until"] = until(now, hours=24)
    doc["overrides"] = [{"id": "a", "type": "plug", "target": "N. Pump", "on": True, "until": until(now, hours=-5)}]
    Settings(doc).check_ahead(now)
    doc["overrides"][0]["until"] = until(now, hours=25)
    with pytest.raises(settings.TooFarAhead, match=r"^overrides\[0\]\.until: must be within 24 hours$"):
        Settings(doc).check_ahead(now)
    doc["overrides"] = []
    doc["maintenance_until"] = until(now, hours=25)
    with pytest.raises(settings.TooFarAhead, match="^maintenance_until: must be within 24 hours$"):
        Settings(doc).check_ahead(now)


@pytest.mark.parametrize("date", ["0001-01-01T00:00:00+14:00", "9999-12-31T23:59:59-14:00"])
def test_a_date_beyond_the_calendar_is_a_refusal_not_a_crash(date):
    doc = settings.factory_default()
    doc["maintenance_until"] = date
    with pytest.raises(settings.SettingsError):
        Settings(doc)
