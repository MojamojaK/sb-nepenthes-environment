import importlib
from unittest.mock import patch

import pytest
import config.device_aliases as device_aliases
from config.device_aliases import (
    cooler_aliases, heater_aliases, uv_aliases, extfan_aliases,
    pump_alias, air_meter_aliases, fogger_alias, allowed_names, room_meter_alias,
)


class TestDeviceAliases:
    def test_cooler_aliases_are_list(self):
        assert isinstance(cooler_aliases, list)
        assert len(cooler_aliases) > 0

    def test_heater_aliases_are_list(self):
        assert isinstance(heater_aliases, list)
        assert len(heater_aliases) > 0

    def test_uv_is_subset_of_heater(self):
        for alias in uv_aliases:
            assert alias in heater_aliases

    def test_pump_alias_is_string(self):
        assert isinstance(pump_alias, str)

    def test_fogger_alias_is_string(self):
        assert isinstance(fogger_alias, str)


class TestAllowedNames:
    def test_is_a_set(self):
        assert isinstance(allowed_names, set)

    def test_contains_all_aliases(self):
        all_aliases = (
            air_meter_aliases + cooler_aliases + heater_aliases
            + extfan_aliases + [fogger_alias, pump_alias]
        )
        for alias in all_aliases:
            assert alias in allowed_names

    @pytest.mark.parametrize("enabled", [False, True])
    def test_no_extra_entries(self, enabled):
        try:
            with patch("config.env.JACKERY_ENABLED", enabled):
                names = importlib.reload(device_aliases).allowed_names
        finally:
            importlib.reload(device_aliases)
        all_aliases = set(
            air_meter_aliases + cooler_aliases + heater_aliases
            + extfan_aliases + [fogger_alias, pump_alias] + ([room_meter_alias] if enabled else [])
        )
        assert names == all_aliases
