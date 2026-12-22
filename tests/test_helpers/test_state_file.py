import json
import logging

from helpers.state_file import set_aside, write_json


def test_writes_and_makes_the_folder(tmp_path):
    path = str(tmp_path / "new" / "x.json")
    assert write_json(path, {"a": 1}) is True
    assert json.load(open(path)) == {"a": 1}
    assert [p.name for p in (tmp_path / "new").iterdir()] == ["x.json"]


def test_a_failing_write_keeps_the_old_file_and_is_logged_once(tmp_path, caplog):
    (tmp_path / "file").write_text("old")
    path = str(tmp_path / "file" / "x.json")
    with caplog.at_level(logging.ERROR):
        assert write_json(path, 1) is False
        assert write_json(path, 1) is False
    assert len(caplog.records) == 1
    assert (tmp_path / "file").read_text() == "old"


def test_a_damaged_file_is_kept_aside(tmp_path):
    path = tmp_path / "x.json"
    path.write_text("[]")
    set_aside(str(path), "not an object")
    assert not path.exists() and (tmp_path / "x.json.bad").read_text() == "[]"
    set_aside(str(path), "gone already")
