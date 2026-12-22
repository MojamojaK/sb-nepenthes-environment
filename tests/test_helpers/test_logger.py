import pytest
import os
import logging
from unittest.mock import patch, MagicMock
from helpers.logger import setup_logger, setup_data_logger, _raise_log_level


class TestSetupLogger:
    def test_returns_logger(self, tmp_path):
        with patch("helpers.logger.DATA_DIR", str(tmp_path)):
            logger = setup_logger("test_app")
            assert isinstance(logger, logging.Logger)
            assert logger.name == "test_app"

    def test_creates_log_file(self, tmp_path):
        with patch("helpers.logger.DATA_DIR", str(tmp_path)):
            logger = setup_logger("test_app")
            logger.info("test message")
            log_path = tmp_path / "test_app.log"
            assert log_path.exists()

    def test_has_file_and_stream_handlers(self, tmp_path):
        with patch("helpers.logger.DATA_DIR", str(tmp_path)):
            logger = setup_logger("test_app2")
            handler_types = [type(h).__name__ for h in logger.handlers]
            assert "TimedRotatingFileHandler" in handler_types
            assert "StreamHandler" in handler_types


    def test_debug_minutes_sets_debug_level(self, tmp_path):
        with patch("helpers.logger.DATA_DIR", str(tmp_path)), \
             patch("helpers.logger.threading") as mock_threading:
            logger = setup_logger("test_debug", debug_minutes=30)
            assert logger.level == logging.DEBUG
            mock_threading.Timer.assert_called_once()
            mock_threading.Timer.return_value.start.assert_called_once()

    def test_debug_timer_is_daemon(self, tmp_path):
        with patch("helpers.logger.DATA_DIR", str(tmp_path)), \
             patch("helpers.logger.threading") as mock_threading:
            setup_logger("test_daemon", debug_minutes=1)
            assert mock_threading.Timer.return_value.daemon is True

    def test_debug_minutes_zero_sets_info_level(self, tmp_path):
        with patch("helpers.logger.DATA_DIR", str(tmp_path)):
            logger = setup_logger("test_no_debug", debug_minutes=0)
            assert logger.level == logging.INFO


class TestRaiseLogLevel:
    def test_raises_to_info(self):
        logger = logging.getLogger("test_raise_level")
        logger.setLevel(logging.DEBUG)
        _raise_log_level(logger)
        assert logger.level == logging.INFO


class TestSetupDataLogger:
    def test_returns_logger(self, tmp_path):
        with patch("helpers.logger.DATA_DIR", str(tmp_path)):
            logger = setup_data_logger("test_app")
            assert isinstance(logger, logging.Logger)
            assert logger.name == "test_app.state"

    def test_does_not_propagate(self, tmp_path):
        with patch("helpers.logger.DATA_DIR", str(tmp_path)):
            logger = setup_data_logger("test_app")
            assert logger.propagate is False

    def test_creates_state_log_file(self, tmp_path):
        with patch("helpers.logger.DATA_DIR", str(tmp_path)):
            logger = setup_data_logger("test_app")
            logger.info("state dump")
            log_path = tmp_path / "test_app_state.log"
            assert log_path.exists()

    def test_only_file_handler(self, tmp_path):
        with patch("helpers.logger.DATA_DIR", str(tmp_path)):
            logger = setup_data_logger("test_app3")
            handler_types = [type(h).__name__ for h in logger.handlers]
            assert "TimedRotatingFileHandler" in handler_types
            assert "StreamHandler" not in handler_types


class TestPackageLoggers:
    def test_package_loggers_write_to_the_same_file(self, tmp_path):
        with patch("helpers.logger.DATA_DIR", str(tmp_path)):
            setup_logger("test_pkg_app", packages=("test_pkg",))
            logging.getLogger("test_pkg.module").info("from a module")
            for h in logging.getLogger("test_pkg").handlers:
                h.flush()
        assert "from a module" in (tmp_path / "test_pkg_app.log").read_text()
        assert logging.getLogger("test_pkg").propagate is False


def test_max_bytes_rotates_by_size(tmp_path):
    with patch("helpers.logger.DATA_DIR", str(tmp_path)):
        logger = setup_logger("test_by_size", max_bytes=200)
        for i in range(30):
            logger.info("line %d", i)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["test_by_size.log", "test_by_size.log.1", "test_by_size.log.2"]


def test_a_card_that_takes_no_files_does_not_stop_the_control(tmp_path, capsys):
    (tmp_path / "file").write_text("")
    with patch("helpers.logger.DATA_DIR", str(tmp_path / "file")):
        logger = setup_logger("test_no_card")
        assert setup_data_logger("test_no_card").handlers == []
    assert [type(h).__name__ for h in logger.handlers] == ["StreamHandler"]


def test_a_failure_can_still_be_read_days_later(tmp_path):
    with patch("helpers.logger.DATA_DIR", str(tmp_path)):
        assert setup_logger("test_kept").handlers[0].backupCount == 168
        assert setup_data_logger("test_kept").handlers[0].backupCount == 48
