import datetime
import logging
from helpers.deep_update import deep_update

logger = logging.getLogger(__name__)


def _is_valid(current_datetime, device_data):
    if "Datetime"  not in device_data:
        return False
    age = current_datetime - device_data["Datetime"]
    # One from the future was stamped before the clock was set back; the next advert brings a right one
    return -datetime.timedelta(minutes=1) <= age <= datetime.timedelta(minutes=15)

def task(data):
    current_datetime = datetime.datetime.now()
    result = {}
    for device_type, mapper in data.items():
        if not isinstance(mapper, dict):
            continue
        for v, entry in mapper.items():
            for alias, device_data in entry.items():
                validity = _is_valid(current_datetime, device_data)
                if not validity:
                    logger.warning("Device %s/%s/%s is INVALID (last seen: %s)", device_type, v, alias, device_data.get("Datetime", "never"))
                result = deep_update(result, {device_type: {v: {alias: {"Valid": validity}}}})
    return result

