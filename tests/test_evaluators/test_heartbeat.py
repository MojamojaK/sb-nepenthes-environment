import pytest
from evaluators.heartbeat import task


class TestHeartbeatEvaluator:
    def test_all_valid_returns_true(self):
        data = {
            "meters": {"v0": {
                "M1": {"Valid": True},
                "M2": {"Valid": True},
            }},
            "plugs": {"v0": {
                "P1": {"Valid": True, "ToggleResult": True},
            }},
        }
        result = task(data)
        assert result["should_heartbeat"] is True

    def test_one_invalid_meter_falls_back(self):
        """One invalid meter does not block, the remaining valid meters are used."""
        data = {
            "meters": {"v0": {
                "M1": {"Valid": True},
                "M2": {"Valid": False},
            }},
            "plugs": {"v0": {
                "P1": {"Valid": True, "ToggleResult": True},
            }},
        }
        result = task(data)
        assert result["should_heartbeat"] is True

    def test_all_meters_invalid_blocks_heartbeat(self):
        data = {
            "meters": {"v0": {
                "M1": {"Valid": False},
                "M2": {"Valid": False},
            }},
            "plugs": {"v0": {
                "P1": {"Valid": True, "ToggleResult": True},
            }},
        }
        result = task(data)
        assert result["should_heartbeat"] is False

    def test_invalid_plug_blocks_heartbeat(self):
        data = {
            "meters": {"v0": {
                "M1": {"Valid": True},
            }},
            "plugs": {"v0": {
                "P1": {"Valid": False, "ToggleResult": True},
            }},
        }
        result = task(data)
        assert result["should_heartbeat"] is False

    def test_toggle_failure_blocks_heartbeat(self):
        data = {
            "meters": {"v0": {
                "M1": {"Valid": True},
            }},
            "plugs": {"v0": {
                "P1": {"Valid": True, "ToggleResult": False},
            }},
        }
        result = task(data)
        assert result["should_heartbeat"] is False

    def test_empty_plugs_blocks_heartbeat(self):
        data = {
            "meters": {"v0": {"M1": {"Valid": True}}},
            "plugs": {"v0": {}},
        }
        result = task(data)
        assert result["should_heartbeat"] is False

    def test_empty_meters_blocks_heartbeat(self):
        data = {
            "meters": {"v0": {}},
            "plugs": {"v0": {"P1": {"Valid": True, "ToggleResult": True}}},
        }
        result = task(data)
        assert result["should_heartbeat"] is False

    def test_missing_valid_defaults_false(self):
        data = {
            "meters": {"v0": {"M1": {}}},
            "plugs": {"v0": {"P1": {}}},
        }
        result = task(data)
        assert result["should_heartbeat"] is False

    def test_missing_toggle_result_defaults_true(self):
        """ToggleResult defaults to True when not present."""
        data = {
            "meters": {"v0": {"M1": {"Valid": True}}},
            "plugs": {"v0": {"P1": {"Valid": True}}},
        }
        result = task(data)
        assert result["should_heartbeat"] is True

    def test_both_empty_blocks_heartbeat(self):
        data = {"meters": {"v0": {}}, "plugs": {"v0": {}}}
        result = task(data)
        assert result["should_heartbeat"] is False

    def test_multiple_plugs_one_invalid(self):
        data = {
            "meters": {"v0": {"M1": {"Valid": True}}},
            "plugs": {"v0": {
                "P1": {"Valid": True, "ToggleResult": True},
                "P2": {"Valid": True, "ToggleResult": False},
            }},
        }
        result = task(data)
        assert result["should_heartbeat"] is False


class TestThreeAnswers:
    def run(self, meters, plugs):
        return task({"meters": {"v0": {str(i): {"Valid": v} for i, v in enumerate(meters)}},
                     "plugs": {"v0": {f"P{i}": {"Valid": v} for i, v in enumerate(plugs)}}})

    def test_one_flaky_plug_or_no_meter_is_no_reason_to_reboot(self):
        for meters, plugs in (([True], [True, False]), ([False], [True, True])):
            result = self.run(meters, plugs)
            assert result["in_control"] is True and result["should_heartbeat"] is False

    def test_without_bluetooth_the_pi_is_not_in_control(self):
        assert self.run([True], [False, False])["in_control"] is False
        assert self.run([True], [])["in_control"] is False

    def test_alive_only_after_five_steady_minutes(self, monkeypatch):
        from evaluators import heartbeat
        clock = [50.0]
        monkeypatch.setattr(heartbeat.time, "monotonic", lambda: clock[0])
        assert self.run([True], [True])["loop_alive"] is False
        clock[0] += 299
        assert self.run([True], [True])["loop_alive"] is False
        clock[0] += 1
        assert self.run([True], [True])["loop_alive"] is True
        assert self.run([True], [False])["loop_alive"] is False
