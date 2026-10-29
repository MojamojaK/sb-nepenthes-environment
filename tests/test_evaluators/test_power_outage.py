import datetime
from evaluators.power_outage import task

NOW = datetime.datetime(2026, 10, 30, 12, 0, 0)


def jackery(status, age_minutes=0):
    return {"jackery": {"BatteryStatus": status, "Battery": 80,
                        "Datetime": NOW - datetime.timedelta(minutes=age_minutes)}}


class TestPowerOutage:
    def test_discharging_means_backup(self):
        assert task(jackery(2), NOW) == {"backup_mode": True}

    def test_idle_on_mains_is_normal(self):
        assert task(jackery(0), NOW) == {"backup_mode": False}

    def test_charging_is_normal(self):
        assert task(jackery(1), NOW) == {"backup_mode": False}

    def test_stale_reading_falls_back_to_normal(self):
        assert task(jackery(2, age_minutes=6), NOW) == {"backup_mode": False}

    def test_reading_at_age_limit_still_counts(self):
        assert task(jackery(2, age_minutes=5), NOW) == {"backup_mode": True}

    def test_no_jackery_data_is_normal(self):
        assert task({}, NOW) == {"backup_mode": False}

    def test_reading_without_datetime_is_normal(self):
        assert task({"jackery": {"BatteryStatus": 2}}, NOW) == {"backup_mode": False}

    def test_defaults_to_current_time(self):
        data = {"jackery": {"BatteryStatus": 2, "Datetime": datetime.datetime.now()}}
        assert task(data) == {"backup_mode": True}


class TestTransitionLogging:
    def test_logs_only_on_transitions(self):
        import evaluators.power_outage as po
        from unittest.mock import patch
        po._was_backup = False
        with patch.object(po.logger, "warning") as warn:
            task(jackery(2), NOW)
            task(jackery(2), NOW)
            assert warn.call_count == 1
            task(jackery(0), NOW)
            assert warn.call_count == 2 and "mains power back" in warn.call_args[0][1]
            task(jackery(2), NOW)
            task(jackery(2, age_minutes=10), NOW)
            assert warn.call_count == 4 and "stale" in warn.call_args[0][1]
        po._was_backup = False
