#!/usr/bin/env python
"""
tools/demo_snapshot.py — the demo box's "golden" snapshot: save it, reset to it
==============================================================================

    python tools/demo_snapshot.py status   # what snapshot exists, and is it whole
    python tools/demo_snapshot.py save     # current demo data becomes the golden
    python tools/demo_snapshot.py reset    # put the demo data back to the golden

Command line only — there is no web route, by design: resetting a database is
not something a browser session should be able to ask for.

A snapshot is three files in ``DEMO_SNAPSHOT_DIR`` (default
``~/qms-demo-snapshots``), which must be OUTSIDE the git checkout:

    golden.sql              mysqldump of the demo schema (tables only)
    golden-attachments.zip  the attachment store, paths relative to its root
    golden.json             manifest: when, which commit, row counts, sha256s

The directory is created 0700 and every file 0600, so only the app user (the
user this runs as, which must be the service's user) can read them. ``save``
keeps the previous golden as ``golden.prev.*`` until the next save.

REFUSALS, all before anything is written
----------------------------------------
1. ``QMS_DEMO_DATA`` must be true and ``DB_NAME`` must be the demo database
   (``solar_seed.DEMO_DB_NAME``), the same two guards as tools/seed_demo.py.
2. The snapshot directory may not be inside the git checkout.
3. ``reset`` refuses when there is no snapshot, or when a file's sha256 no
   longer matches the manifest.
4. ``reset`` refuses while the app is running: it takes the app's own
   single-worker lock (``wsgi.lock_path()``'s rule) and holds it for the whole
   restore, so the app cannot start half way through either. Stop the service
   first (``~/ops/reset_demo.sh`` does stop, reset, start).

``reset`` drops EVERY table in the demo schema, loads golden.sql, replaces the
attachment store with the archive, then checks each table's row count against
the manifest. ``tools/backup_db.py`` is not used because it needs MySQL
privileges (PROCESS, EVENT) a demo box's DB user may not hold; this dumps with
``--single-transaction --no-tablespaces --skip-events``.
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import zipfile

REPO = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

import db                    # noqa: E402  reads .env (load_dotenv, no override)

SQL, ZIP, MANIFEST = "golden.sql", "golden-attachments.zip", "golden.json"


# ── configuration and guards ────────────────────────────────────────────────

def snapshot_dir() -> pathlib.Path:
    raw = (os.getenv("DEMO_SNAPSHOT_DIR") or "").strip()
    return (pathlib.Path(raw).expanduser() if raw
            else pathlib.Path.home() / "qms-demo-snapshots").resolve()


def _inside(child: pathlib.Path, parent: pathlib.Path) -> bool:
    try:
        child.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False


def guard_refusal() -> str:
    """'' when this box may be snapshotted / reset, else the reason."""
    import solar_seed as SS
    if (os.getenv("QMS_DEMO_DATA") or "").strip().lower() != "true":
        return "QMS_DEMO_DATA is not true; this tool only runs on a demo box."
    if db.CONFIG["name"] != SS.DEMO_DB_NAME:
        return (f"DB_NAME is {db.CONFIG['name']!r}; this tool only touches "
                f"{SS.DEMO_DB_NAME!r}.")
    if _inside(snapshot_dir(), REPO):
        return (f"the snapshot directory {snapshot_dir()} is inside the git "
                f"checkout {REPO}; set DEMO_SNAPSHOT_DIR outside it.")
    return ""


def lock_path() -> pathlib.Path:
    """The app's single-worker lock. MIRRORS wsgi.lock_path(), which cannot be
    imported: importing wsgi takes the lock."""
    override = (os.getenv("QMS_LOCK_FILE") or "").strip()
    if override:
        return pathlib.Path(override)
    key = f"{db.CONFIG['host']}-{db.CONFIG['port']}-{db.CONFIG['name']}"
    safe = "".join(c if (c.isalnum() or c in "-_") else "_" for c in key)
    return pathlib.Path(tempfile.gettempdir()) / f"qms-{safe}.lock"


def take_app_lock():
    """(handle, '') holding the app's lock, (None, '') when there is no lock
    directory (the service is stopped and systemd removed it), or
    (None, reason) when the app is running."""
    import fcntl
    path = lock_path()
    if not path.parent.exists():
        return None, ""
    try:
        handle = open(path, "a+")
    except OSError as exc:
        return None, f"cannot open the app lock {path} ({exc})"
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return None, f"the app is running (it holds {path}); stop the service first"
    return handle, ""


# ── mysql plumbing ──────────────────────────────────────────────────────────

class _Creds:
    """A 0600 defaults file in a private temp dir, so no password is on argv."""

    def __enter__(self):
        self._dir = tempfile.mkdtemp(prefix="qms-snap-")
        os.chmod(self._dir, 0o700)
        self.path = os.path.join(self._dir, "my.cnf")
        fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        c = db.CONFIG
        pw = str(c["password"]).replace("\\", "\\\\").replace('"', '\\"')
        with os.fdopen(fd, "w") as f:
            f.write("[client]\n"
                    f"user={c['user']}\n"
                    f"password=\"{pw}\"\n"
                    f"host={c['host']}\n"
                    f"port={c['port']}\n")
        return self.path

    def __exit__(self, *exc):
        shutil.rmtree(self._dir, ignore_errors=True)


def _mysql(cnf: str, sql: str) -> list[list[str]]:
    out = subprocess.run(
        ["mysql", f"--defaults-extra-file={cnf}", "-N", "-B", db.CONFIG["name"],
         "-e", sql], check=True, capture_output=True, text=True).stdout
    return [line.split("\t") for line in out.splitlines() if line]


def _tables(cnf: str) -> list[str]:
    return sorted(r[0] for r in _mysql(cnf, "SHOW TABLES"))


def row_counts(cnf: str) -> dict:
    return {t: int(_mysql(cnf, f"SELECT COUNT(*) FROM `{t}`")[0][0])
            for t in _tables(cnf)}


def _sha(path: pathlib.Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _git_head() -> str:
    try:
        return subprocess.run(["git", "-C", str(REPO), "rev-parse", "HEAD"],
                              capture_output=True, text=True,
                              check=True).stdout.strip()
    except Exception:
        return ""


def _private_write(path: pathlib.Path) -> int:
    return os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)


# ── the snapshot ────────────────────────────────────────────────────────────

def load_manifest(d: pathlib.Path) -> tuple[dict | None, str]:
    """(manifest, '') when a whole snapshot is there, else (None, reason)."""
    m = d / MANIFEST
    if not m.is_file():
        return None, f"no snapshot in {d} (run: python tools/demo_snapshot.py save)"
    manifest = json.loads(m.read_text())
    for name in (SQL, ZIP):
        p = d / name
        if not p.is_file():
            return None, f"the snapshot in {d} is missing {name}"
        if _sha(p) != manifest["sha256"].get(name):
            return None, f"{name} in {d} does not match its manifest sha256"
    return manifest, ""


def save() -> int:
    import attachment
    d = snapshot_dir()
    d.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(d, 0o700)
    tmp = {n: d / f".{n}.tmp" for n in (SQL, ZIP, MANIFEST)}

    with _Creds() as cnf:
        with os.fdopen(_private_write(tmp[SQL]), "wb") as f:
            subprocess.run(
                ["mysqldump", f"--defaults-extra-file={cnf}", "--single-transaction",
                 "--no-tablespaces", "--skip-events", "--skip-triggers",
                 "--hex-blob", db.CONFIG["name"]],
                stdout=f, check=True)
        counts = row_counts(cnf)

    root = attachment.root()
    with os.fdopen(_private_write(tmp[ZIP]), "wb") as f:
        with zipfile.ZipFile(f, "w", zipfile.ZIP_DEFLATED) as z:
            if root.is_dir():
                for p in sorted(root.rglob("*")):
                    if p.is_file():
                        z.write(p, p.relative_to(root).as_posix())

    manifest = {
        "saved_at": datetime.datetime.now().isoformat(timespec="seconds"),
        "database": db.CONFIG["name"],
        "git_head": _git_head(),
        "attachment_root": str(root),
        "row_counts": counts,
        "sha256": {SQL: _sha(tmp[SQL]), ZIP: _sha(tmp[ZIP])},
    }
    with os.fdopen(_private_write(tmp[MANIFEST]), "w") as f:
        json.dump(manifest, f, indent=2, sort_keys=True)

    for n in (SQL, ZIP, MANIFEST):           # keep one previous golden
        cur = d / n
        if cur.exists():
            os.replace(cur, d / n.replace("golden.", "golden.prev.").replace(
                "golden-", "golden.prev-"))
    for n in (SQL, ZIP, MANIFEST):
        os.replace(tmp[n], d / n)
    for p in d.iterdir():
        os.chmod(p, 0o600)

    print(f"Saved the golden snapshot to {d}")
    print(f"  {sum(counts.values())} rows in {len(counts)} tables, "
          f"commit {manifest['git_head'][:7] or '?'}")
    return 0


def reset() -> int:
    import attachment
    d = snapshot_dir()
    manifest, why = load_manifest(d)
    if manifest is None:
        print(f"REFUSED: {why}. Nothing changed.")
        return 3
    lock, why = take_app_lock()
    if why:
        print(f"REFUSED: {why}. Nothing changed.")
        return 4
    try:
        with _Creds() as cnf:
            drop = _tables(cnf)
            if drop:
                _mysql(cnf, "SET FOREIGN_KEY_CHECKS=0; "
                       + " ".join(f"DROP TABLE `{t}`;" for t in drop))
            with open(d / SQL, "rb") as f:
                subprocess.run(["mysql", f"--defaults-extra-file={cnf}",
                                db.CONFIG["name"]], stdin=f, check=True)
            counts = row_counts(cnf)

        root = attachment.root()
        if root.exists():
            shutil.rmtree(root)
        root.mkdir(parents=True)
        with zipfile.ZipFile(d / ZIP) as z:
            for info in z.infolist():
                target = (root / info.filename).resolve()
                if not _inside(target, root):
                    print(f"REFUSED: archive member {info.filename!r} escapes the "
                          f"attachment root; the database WAS restored.")
                    return 5
            z.extractall(root)
    finally:
        if lock is not None:
            lock.close()

    want = manifest["row_counts"]
    if counts != want:
        diff = sorted(set(want) | set(counts))
        print("RESET DONE BUT ROW COUNTS DIFFER FROM THE MANIFEST:")
        for t in diff:
            if want.get(t) != counts.get(t):
                print(f"  {t}: snapshot {want.get(t)}  now {counts.get(t)}")
        return 6
    print(f"Reset {db.CONFIG['name']} to the golden snapshot of "
          f"{manifest['saved_at']} (commit {manifest['git_head'][:7] or '?'}): "
          f"{sum(counts.values())} rows in {len(counts)} tables match.")
    return 0


def status() -> int:
    d = snapshot_dir()
    manifest, why = load_manifest(d)
    if manifest is None:
        print(why)
        return 3
    counts = manifest["row_counts"]
    print(f"Golden snapshot in {d}: saved {manifest['saved_at']}, commit "
          f"{manifest['git_head'][:7] or '?'}, {sum(counts.values())} rows in "
          f"{len(counts)} tables; files match their sha256.")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("command", choices=("save", "reset", "status"))
    args = ap.parse_args(argv)
    why = guard_refusal()
    if why:
        print(f"REFUSED: {why}")
        return 2
    return {"save": save, "reset": reset, "status": status}[args.command]()


if __name__ == "__main__":
    sys.exit(main())
