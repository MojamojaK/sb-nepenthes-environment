from config.env import JACKERY_ENABLED

cooler_aliases = ["N. Peltier Upper", "N. Peltier Lower"]
heater_aliases = ["N. UV", "N. Heater"]
uv_aliases = ["N. UV"]
extfan_aliases = ["N. ExtFan"]
pump_alias = "N. Pump"
air_meter_aliases = ["N. Meter 1", "N. Meter 2"]
# Room outside the enclosure. Reporting and the backup-mode room check only:
# it never counts towards the heartbeat or the enclosure temperature logic.
# Only looked for when JACKERY_ENABLED.
room_meter_alias = "Nepenthes Room"
fogger_alias = "N. Fogger"

allowed_names = set(
    air_meter_aliases + cooler_aliases + heater_aliases + extfan_aliases
    + [fogger_alias, pump_alias] + ([room_meter_alias] if JACKERY_ENABLED else [])
)
