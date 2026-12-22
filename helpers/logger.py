import logging
import logging.handlers
import os
import sys
import threading

from config.paths import DATA_DIR

HOURS_KEPT = 7 * 24        # nepenthes.log, about 100 KB an hour
STATE_HOURS_KEPT = 2 * 24  # nepenthes_state.log, about 3 MB an hour


def _file_handler(log_path, max_bytes=0, hours=HOURS_KEPT):
    """None when the file can't be opened: with a full or read-only card the plants still need control."""
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        if max_bytes:
            return logging.handlers.RotatingFileHandler(log_path, maxBytes=max_bytes, backupCount=2)
        return logging.handlers.TimedRotatingFileHandler(log_path, when="H", backupCount=hours)
    except OSError as e:
        print(f"No log file: {e}", file=sys.stderr)
        return None


def setup_logger(name, debug_minutes=0, packages=(), max_bytes=0):
    """Log to data/<name>.log and stdout.

    ``packages`` (e.g. "drivers") also write their module loggers there at INFO;
    otherwise only WARNING and above reach stderr through logging's fallback.

    ``max_bytes`` rotates by size, for scripts cron starts afresh: hourly rotation counts from the file's
    last change, so a file written every minute would never rotate.
    """
    logger = logging.getLogger(name)
    if debug_minutes > 0:
        logger.setLevel(logging.DEBUG)
        timer = threading.Timer(debug_minutes * 60, _raise_log_level, args=[logger])
        timer.daemon = True
        timer.start()
    else:
        logger.setLevel(logging.INFO)

    log_path = os.path.join(DATA_DIR, f"{name}.log")
    formatter = logging.Formatter("%(asctime)s %(levelname)s %(message)s")
    handlers = [h for h in (_file_handler(log_path, max_bytes),) if h]

    handlers.append(logging.StreamHandler())
    for handler in handlers:
        handler.setFormatter(formatter)
        logger.addHandler(handler)
    for package in packages:
        package_logger = logging.getLogger(package)
        package_logger.setLevel(logging.INFO)
        package_logger.propagate = False
        for handler in handlers:
            package_logger.addHandler(handler)
    return logger


def setup_data_logger(name):
    """Set up a separate logger for state dumps that only writes to its own file (no stdout)."""
    logger = logging.getLogger(f"{name}.state")
    logger.setLevel(logging.INFO)
    logger.propagate = False

    file_handler = _file_handler(os.path.join(DATA_DIR, f"{name}_state.log"), hours=STATE_HOURS_KEPT)
    if file_handler:
        file_handler.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
        logger.addHandler(file_handler)
    return logger


def _raise_log_level(logger):
    logger.setLevel(logging.INFO)
    logger.info("Debug period ended, log level raised to INFO")
