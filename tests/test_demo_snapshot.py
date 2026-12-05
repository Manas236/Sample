"""
tools/demo_snapshot.py — the refusals, which are what keep a reset safe.

The dump and the restore themselves need a MySQL server and are proved on the
demo box (save, reset, compare row counts), not here.
"""
import ast
import fcntl
import json
import os
import pathlib
import sys
import tempfile

import pytest

REPO = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "tools"))

import db                    # noqa: E402
import demo_snapshot as DSN  # noqa: E402


@pytest.fixture()
def demo_box(monkeypatch, tmp_path):
    monkeypatch.setenv("QMS_DEMO_DATA", "true")
    monkeypatch.setitem(db.CONFIG, "name", "qms_demo")
    monkeypatch.setenv("DEMO_SNAPSHOT_DIR", str(tmp_path / "snaps"))
    return tmp_path / "snaps"


def test_refuses_unless_demo_data_is_on(demo_box, monkeypatch):
    monkeypatch.setenv("QMS_DEMO_DATA", "false")
    assert DSN.main(["status"]) == 2


def test_refuses_any_other_database(demo_box, monkeypatch):
    monkeypatch.setitem(db.CONFIG, "name", "qms")
    assert "only touches" in DSN.guard_refusal()
    assert DSN.main(["reset"]) == 2


def test_refuses_a_snapshot_dir_inside_the_checkout(demo_box, monkeypatch):
    monkeypatch.setenv("DEMO_SNAPSHOT_DIR", str(REPO / "snapshots"))
    assert "inside the git checkout" in DSN.guard_refusal()
    assert DSN.main(["save"]) == 2


def test_reset_refuses_when_there_is_no_snapshot(demo_box, capsys):
    assert DSN.main(["reset"]) == 3
    assert "no snapshot" in capsys.readouterr().out


def test_reset_refuses_a_snapshot_that_no_longer_matches(demo_box, capsys):
    demo_box.mkdir()
    (demo_box / DSN.SQL).write_text("-- dump\n")
    (demo_box / DSN.ZIP).write_bytes(b"PK\x05\x06" + b"\0" * 18)
    (demo_box / DSN.MANIFEST).write_text(json.dumps({
        "sha256": {DSN.SQL: DSN._sha(demo_box / DSN.SQL),
                   DSN.ZIP: DSN._sha(demo_box / DSN.ZIP)}}))
    assert DSN.load_manifest(demo_box)[0] is not None
    (demo_box / DSN.SQL).write_text("-- tampered\n")
    assert DSN.main(["reset"]) == 3
    assert "does not match" in capsys.readouterr().out


def test_reset_refuses_while_the_app_holds_its_lock(demo_box, monkeypatch, tmp_path):
    lock = tmp_path / "run" / "qms.lock"
    lock.parent.mkdir()
    monkeypatch.setenv("QMS_LOCK_FILE", str(lock))
    held = open(lock, "a+")
    fcntl.flock(held.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        handle, why = DSN.take_app_lock()
        assert handle is None and "the app is running" in why
    finally:
        held.close()
    handle, why = DSN.take_app_lock()
    assert handle is not None and why == ""
    handle.close()


def test_a_missing_lock_directory_means_the_service_is_stopped(monkeypatch, tmp_path):
    monkeypatch.setenv("QMS_LOCK_FILE", str(tmp_path / "gone" / "qms.lock"))
    assert DSN.take_app_lock() == (None, "")


@pytest.mark.parametrize("override", ["", "/run/x/qms.lock"])
def test_the_lock_path_mirrors_wsgi(monkeypatch, override):
    """wsgi.lock_path() cannot be imported (importing wsgi takes the lock), so
    its source is executed here and compared with the copy."""
    tree = ast.parse((REPO / "wsgi.py").read_text())
    fn = next(n for n in tree.body
              if isinstance(n, ast.FunctionDef) and n.name == "lock_path")
    ns = {"os": os, "pathlib": pathlib, "tempfile": tempfile, "db": db}
    exec(compile(ast.Module(body=[fn], type_ignores=[]), "wsgi.py", "exec"), ns)
    monkeypatch.setenv("QMS_LOCK_FILE", override)
    assert ns["lock_path"]() == DSN.lock_path()
