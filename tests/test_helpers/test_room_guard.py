import json
import datetime
import pytest
from helpers.room_guard import check_room_guard, ROOM_RISE_LIMIT, ROOM_PAUSE_MINUTES

T0 = datetime.datetime(2026, 10, 30, 12, 0, 0)


def at(minutes):
    return T0 + datetime.timedelta(minutes=minutes)


@pytest.fixture
def state_path(tmp_path):
    return str(tmp_path / "room_guard_state.json")


class TestRoomGuard:
    def test_not_requested_means_no_cooling(self, state_path):
        assert check_room_guard(T0, False, 25.0, state_path) is False

    def test_allows_cooling_and_records_baseline(self, state_path):
        assert check_room_guard(T0, True, 25.0, state_path) is True
        with open(state_path) as f:
            assert json.load(f) == {"session_start_room": 25.0}

    def test_allows_small_rise(self, state_path):
        check_room_guard(at(0), True, 25.0, state_path)
        assert check_room_guard(at(10), True, 25.0 + ROOM_RISE_LIMIT - 0.1, state_path) is True

    def test_pauses_on_rise_and_resumes_after_pause(self, state_path):
        check_room_guard(at(0), True, 25.0, state_path)
        assert check_room_guard(at(10), True, 25.0 + ROOM_RISE_LIMIT, state_path) is False
        assert check_room_guard(at(10 + ROOM_PAUSE_MINUTES - 1), True, 24.0, state_path) is False
        # Pause over: a new session starts with a fresh baseline
        assert check_room_guard(at(10 + ROOM_PAUSE_MINUTES), True, 26.5, state_path) is True
        with open(state_path) as f:
            assert json.load(f) == {"session_start_room": 26.5}

    def test_session_end_clears_baseline(self, state_path):
        check_room_guard(at(0), True, 25.0, state_path)
        check_room_guard(at(5), False, 25.0, state_path)
        check_room_guard(at(6), True, 27.0, state_path)
        assert check_room_guard(at(7), True, 27.5, state_path) is True

    def test_no_room_temperature_never_blocks(self, state_path):
        assert check_room_guard(at(0), True, None, state_path) is True
        assert check_room_guard(at(30), True, None, state_path) is True

    def test_room_meter_dies_mid_session(self, state_path):
        check_room_guard(at(0), True, 25.0, state_path)
        assert check_room_guard(at(5), True, None, state_path) is True

    def test_corrupt_state_file_is_ignored(self, state_path):
        with open(state_path, "w") as f:
            f.write("{not json")
        assert check_room_guard(T0, True, 25.0, state_path) is True

    def test_unwritable_state_does_not_raise(self, tmp_path):
        blocked = tmp_path / "file"
        blocked.write_text("x")
        path = str(blocked / "state.json")   # parent is a file, so writes fail
        assert check_room_guard(T0, True, 25.0, path) is True
