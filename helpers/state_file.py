"""Small JSON files that another process may read at any moment, or that a power cut may hit."""
import json
import logging
import os

logger = logging.getLogger(__name__)

_failing = set()


def write_json(path, value):
    """Replace the file in one step: a reader sees the old text or the new one, never an empty file.

    Never raises; returns False when it didn't work (a full or read-only card), which is logged once per file."""
    tmp = f"{path}.{os.getpid()}.new"
    try:
        directory = os.path.dirname(path)
        if directory:
            os.makedirs(directory, exist_ok=True)
        with open(tmp, "w") as f:
            json.dump(value, f)
        os.replace(tmp, path)
    except OSError as e:
        if path not in _failing:
            logger.error("Can't write %s: %s", path, e)
            _failing.add(path)
        return False
    _failing.discard(path)
    return True


def set_aside(path, why):
    """Keep a damaged file for a look later, and out of the way now."""
    logger.error("%s is damaged (%s), kept as %s.bad", path, why, os.path.basename(path))
    try:
        os.replace(path, path + ".bad")
    except OSError:
        pass
