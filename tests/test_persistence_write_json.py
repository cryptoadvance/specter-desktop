"""JSON write tests without bitcoind or browser fixtures."""

import json
import os
import stat
from pathlib import Path

import pytest

from cryptoadvance.specter import persistence
from cryptoadvance.specter.persistence import _write_json_file, read_json_file
from cryptoadvance.specter.specter_error import SpecterError


@pytest.fixture
def path(tmp_path):
    return tmp_path / "config.json"


@pytest.fixture
def backup(path):
    return Path(str(path) + ".bkp")


@pytest.fixture
def interrupted_write(monkeypatch):
    def dump(content, f, **kwargs):
        f.write('{"value": "ne')
        f.flush()
        raise KeyboardInterrupt()

    monkeypatch.setattr(persistence.json, "dump", dump)


@pytest.fixture(params=["hard link", "copy"])
def backup_method(request, monkeypatch):
    if request.param == "copy":

        def no_hard_links(*args, **kwargs):
            raise PermissionError("Operation not permitted")

        monkeypatch.setattr(os, "link", no_hard_links)


def test_write_keeps_previous_version_as_backup(path, backup, backup_method):
    for value in ("first", "second", "third"):
        _write_json_file({"value": value}, str(path))
    assert json.loads(path.read_text()) == {"value": "third"}
    assert json.loads(backup.read_text()) == {"value": "second"}
    assert sorted(path.parent.iterdir()) == [path, backup]
    if os.name == "posix":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        assert stat.S_IMODE(backup.stat().st_mode) == 0o600


def test_interrupted_first_write_leaves_no_file(path, interrupted_write):
    with pytest.raises(KeyboardInterrupt):
        _write_json_file({"value": "new"}, str(path))
    assert list(path.parent.iterdir()) == []


def test_interrupted_write_keeps_current_version(
    path, backup, backup_method, interrupted_write
):
    path.write_text('{"value": "current"}')
    backup.write_text('{"value": "previous"}')
    with pytest.raises(KeyboardInterrupt):
        _write_json_file({"value": "new"}, str(path))
    assert json.loads(path.read_text()) == {"value": "current"}
    assert json.loads(backup.read_text()) == {"value": "current"}
    assert sorted(path.parent.iterdir()) == [path, backup]


def test_file_is_replaced_only_by_complete_json(path, monkeypatch):
    path.write_text('{"value": "current"}')
    real_replace = os.replace
    replaced = []

    def replace(src, dst):
        if dst == str(path):
            assert Path(src).parent == path.parent
            assert json.loads(Path(src).read_text()) == {"value": "new"}
        assert json.loads(path.read_text()) == {"value": "current"}
        replaced.append(dst)
        real_replace(src, dst)

    monkeypatch.setattr(os, "replace", replace)
    _write_json_file({"value": "new"}, str(path))
    assert replaced == [str(path) + ".bkp", str(path)]
    assert json.loads(path.read_text()) == {"value": "new"}


@pytest.fixture
def locked_path(path, monkeypatch):
    real_replace = os.replace

    def replace(src, dst):
        if dst == str(path):
            raise PermissionError("file is used by another process")
        real_replace(src, dst)

    monkeypatch.setattr(os, "replace", replace)


def test_failed_replace_keeps_current_version(path, backup, locked_path):
    path.write_text('{"value": "current"}')
    with pytest.raises(SpecterError, match="old version has been restored"):
        _write_json_file({"value": "new"}, str(path))
    assert json.loads(path.read_text()) == {"value": "current"}
    assert sorted(path.parent.iterdir()) == [path, backup]


def test_failed_backup_copy_keeps_both_versions(path, backup, monkeypatch):
    path.write_text('{"value": "current"}')
    backup.write_text('{"value": "previous"}')

    def no_hard_links(*args, **kwargs):
        raise PermissionError("Operation not permitted")

    def disk_full(src, dst):
        Path(dst).write_text('{"val')
        raise OSError("No space left on device")

    monkeypatch.setattr(os, "link", no_hard_links)
    monkeypatch.setattr(persistence.shutil, "copyfile", disk_full)
    with pytest.raises(SpecterError, match="old version has been restored"):
        _write_json_file({"value": "new"}, str(path))
    assert json.loads(path.read_text()) == {"value": "current"}
    assert json.loads(backup.read_text()) == {"value": "previous"}
    assert sorted(path.parent.iterdir()) == [path, backup]


@pytest.mark.parametrize("damaged", [None, "", '{"value": "cur'])
def test_failed_write_restores_missing_or_damaged_file(path, backup, damaged):
    if damaged is not None:
        path.write_text(damaged)
    backup.write_text('{"value": "previous"}')
    with pytest.raises(SpecterError, match="old version has been restored"):
        _write_json_file({"value": object()}, str(path))
    assert json.loads(path.read_text()) == {"value": "previous"}


def test_failed_write_without_usable_backup_says_so(path, backup):
    path.write_text("damaged")
    backup.write_text("damaged too")
    with pytest.raises(SpecterError, match="no usable backup exists"):
        _write_json_file({"value": object()}, str(path))
    assert path.read_text() == "damaged"


def test_damaged_file_does_not_replace_valid_backup(path, backup):
    path.write_text('{"value": "cur')
    backup.write_text('{"value": "previous"}')
    _write_json_file({"value": "new"}, str(path))
    assert json.loads(path.read_text()) == {"value": "new"}
    assert json.loads(backup.read_text()) == {"value": "previous"}


def test_failed_recovery_keeps_backup(path, backup, locked_path):
    path.write_text("")
    backup.write_text('{"value": "previous"}')
    with pytest.raises(PermissionError):
        read_json_file(str(path))
    assert path.exists()
    assert json.loads(backup.read_text()) == {"value": "previous"}
