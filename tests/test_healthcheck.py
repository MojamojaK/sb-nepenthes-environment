from unittest.mock import patch

import healthcheck


def test_security_is_watched_in_maintenance_mode_too():
    with patch.object(healthcheck, "MAINTANECE_MODE", True), \
            patch.object(healthcheck.journal_watch, "check") as check, \
            patch.object(healthcheck.security_alerts, "flush") as flush:
        healthcheck.main()
    check.assert_called_once()
    flush.assert_called_once()


def test_a_failing_journal_does_not_stop_the_health_check():
    with patch.object(healthcheck.journal_watch, "check", side_effect=RuntimeError), \
            patch.object(healthcheck.security_alerts, "flush") as flush, \
            patch.object(healthcheck, "MAC_SETTINGS", False), \
            patch.object(healthcheck, "_get_nepenthes_pid", return_value=-1), \
            patch.object(healthcheck, "_start_nep_process") as start:
        healthcheck.main()
    flush.assert_called_once()
    start.assert_called_once()


def test_no_setcap_once_root_has_its_own_helper(tmp_path):
    with patch.object(healthcheck, "ROOT_BLUEPY_HELPER", str(tmp_path)), \
            patch.object(healthcheck.subprocess, "run") as run:
        healthcheck._setcap_bluepy()
    run.assert_not_called()
