import datetime
import os
import runpy
from unittest.mock import Mock, patch

import pytest

from config import env
import nepenthes


class TestRun:
    @patch("nepenthes.main")
    def test_normal_exit_does_not_log_exception(self, mock_main):
        with patch.object(nepenthes.logger, "exception") as mock_log:
            nepenthes.run()
            mock_log.assert_not_called()

    @patch("nepenthes.main", side_effect=RuntimeError("something broke"))
    def test_fatal_crash_is_logged(self, mock_main):
        with patch.object(nepenthes.logger, "exception") as mock_log:
            with pytest.raises(RuntimeError, match="something broke"):
                nepenthes.run()
            mock_log.assert_called_once_with("Fatal crash")

    @patch("nepenthes.main", side_effect=RuntimeError("something broke"))
    def test_fatal_crash_is_reraised(self, mock_main):
        with patch.object(nepenthes.logger, "exception"):
            with pytest.raises(RuntimeError, match="something broke"):
                nepenthes.run()


class TestJackeryFlag:
    """JACKERY_ENABLED is off by default and keeps the Jackery out of the control loop."""

    def test_off_unless_set_to_1(self):
        for value, expected in [(None, False), ("", False), ("0", False), ("1", True)]:
            environ = {k: v for k, v in os.environ.items() if k != "JACKERY_ENABLED"}
            if value is not None:
                environ["JACKERY_ENABLED"] = value
            with patch.dict(os.environ, environ, clear=True), patch("os.path.exists", return_value=False):
                assert runpy.run_path(env.__file__)["JACKERY_ENABLED"] is expected

    @pytest.mark.parametrize("enabled", [False, True])
    def test_scanner_hook(self, enabled):
        with patch.object(nepenthes, "JACKERY_ENABLED", enabled), \
                patch("nepenthes.bluepy.btle.Scanner"), \
                patch.object(nepenthes, "SwitchbotScanDelegate") as delegate:
            nepenthes._build_scanner({})
        assert delegate.call_args[0][2] == (nepenthes._jackery.on_discovery if enabled else None)

    def test_off_never_polls(self):
        with patch.object(nepenthes, "JACKERY_ENABLED", False), \
                patch.object(nepenthes._jackery, "poll") as poll:
            nepenthes._poll_jackery()
        poll.assert_not_called()

    @pytest.mark.parametrize("enabled", [False, True])
    def test_backup_mode_needs_the_flag(self, enabled):
        data = {"jackery": {"BatteryStatus": 2, "Datetime": datetime.datetime.now()}}
        others = ["evaluate_data_validity", "evaluate_plug_state", "execute_desired_states", "evaluate_overloaded",
                  "evaluate_heartbeat", "execute_heartbeat", "execute_log_push"]
        with patch.multiple(nepenthes, JACKERY_ENABLED=enabled,
                            **{name: Mock(task=Mock(return_value={})) for name in others}):
            assert nepenthes._process(data).get("backup_mode", False) is enabled


@patch.object(nepenthes, "JACKERY_ENABLED", True)
class TestPollJackery:
    def test_reading_is_merged_into_data(self):
        with patch.object(nepenthes, "_data", {}), \
                patch.object(nepenthes._jackery, "poll", return_value={"jackery": {"Battery": 80}}):
            nepenthes._poll_jackery()
            assert nepenthes._data == {"jackery": {"Battery": 80}}

    def test_no_reading_leaves_data(self):
        with patch.object(nepenthes, "_data", {"meters": {}}), \
                patch.object(nepenthes._jackery, "poll", return_value=None):
            nepenthes._poll_jackery()
            assert nepenthes._data == {"meters": {}}

    def test_unexpected_error_does_not_escape(self):
        with patch.object(nepenthes._jackery, "poll", side_effect=RuntimeError("bluepy exploded")), \
                patch.object(nepenthes.logger, "error") as log:
            nepenthes._poll_jackery()
        log.assert_called_once()
