import pytest
import json
import os
from unittest.mock import patch
from executors.heartbeat import task, _do_heartbeat


class TestHeartbeatExecutor:
    def test_writes_heartbeat_when_should_heartbeat(self, tmp_path):
        with patch("executors.heartbeat.DATA_DIR", str(tmp_path)):
            result = task({"in_control": True})
            hb_path = tmp_path / "heartbeat.json"
            assert hb_path.exists()
            data = json.loads(hb_path.read_text())
            assert "timestamp" in data

    def test_no_heartbeat_when_should_not(self, tmp_path):
        with patch("executors.heartbeat.DATA_DIR", str(tmp_path)):
            result = task({"in_control": False})
            hb_path = tmp_path / "heartbeat.json"
            assert not hb_path.exists()

    def test_no_heartbeat_when_missing_key(self, tmp_path):
        with patch("executors.heartbeat.DATA_DIR", str(tmp_path)):
            result = task({})
            hb_path = tmp_path / "heartbeat.json"
            assert not hb_path.exists()

    def test_returns_empty_dict(self, tmp_path):
        with patch("executors.heartbeat.DATA_DIR", str(tmp_path)):
            result = task({"in_control": True})
            assert result == {}

    def test_returns_empty_dict_when_skipped(self):
        result = task({"in_control": False})
        assert result == {}

    def test_heartbeat_json_has_iso_timestamp(self, tmp_path):
        with patch("executors.heartbeat.DATA_DIR", str(tmp_path)):
            task({"in_control": True})
            hb_path = tmp_path / "heartbeat.json"
            data = json.loads(hb_path.read_text())
            # Verify it's a valid ISO format timestamp
            from datetime import datetime
            parsed = datetime.fromisoformat(data["timestamp"])
            assert isinstance(parsed, datetime)

    def test_heartbeat_overwrites_previous(self, tmp_path):
        with patch("executors.heartbeat.DATA_DIR", str(tmp_path)):
            task({"in_control": True})
            first_data = json.loads((tmp_path / "heartbeat.json").read_text())
            task({"in_control": True})
            second_data = json.loads((tmp_path / "heartbeat.json").read_text())
            # Both should be valid, second should be >= first
            assert second_data["timestamp"] >= first_data["timestamp"]

    def test_a_reader_never_sees_a_half_written_file(self, tmp_path):
        """healthcheck rebooted a healthy Pi five times because it read the file while it was empty."""
        path = tmp_path / "heartbeat.json"
        path.write_text('{"timestamp": "2026-12-18T09:02:06"}')
        seen = []
        real = json.dump
        def dump(value, f):
            seen.append(json.loads(path.read_text())["timestamp"])
            real(value, f)
            f.flush()
            seen.append(json.loads(path.read_text())["timestamp"])
        with patch("executors.heartbeat.DATA_DIR", str(tmp_path)), patch("helpers.state_file.json.dump", dump):
            task({"in_control": True})
        assert seen == ["2026-12-18T09:02:06"] * 2
        assert json.loads(path.read_text())["timestamp"] > "2026-12-18T09:02:06"

    def test_a_full_card_does_not_stop_the_loop(self, tmp_path):
        with patch("executors.heartbeat.DATA_DIR", str(tmp_path)), \
                patch("helpers.state_file.open", side_effect=OSError(28, "No space left"), create=True):
            assert task({"in_control": True}) == {}
