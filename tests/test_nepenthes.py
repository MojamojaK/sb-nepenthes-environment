from unittest.mock import patch

import pytest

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
