"""The library: deleting an experiment, clearing the library, and the library lock.

The merge (``containment/host/results.py``) only ever inserts. Deleting is the one
way an experiment leaves the library (ADR 0006): a separate, explicit action that
removes a whole experiment's recorded history and never edits one. A deleted
experiment's raw copy under ``runs/`` is removed too once no experiment left in
the library depends on it, so a later merge cannot bring it back. Analysis output
(``output/<slug>/``) is never touched, and its folder keeps reserving its slug
(see ``experiment_names``).

Stdlib only: the observer imports this module, so it ships into the VM.
"""

import errno
import fcntl
import os
import re
import shutil
import sqlite3
from contextlib import contextmanager
from pathlib import Path

import experiment_names

LIBRARY_NAME = "library.sqlite"
# SQLite may leave these beside the library; they belong to it.
LIBRARY_SIDECARS = ("-wal", "-shm", "-journal")
RAW_COPIES = "runs"
RAW_DB_NAME = "experiments.sqlite"
LOCK_NAME = ".library.lock"
# The folder name sync_results gives each copy-out: YYYYmmdd-HHMMSS.
_COPY_OUT_NAME = re.compile(r"\d{8}-\d{6}")
# Children before parents, so foreign keys hold at every step.
_EXPERIMENT_ROWS = (
    ("events", "run_id"),
    ("participants", "run_id"),
    ("experiment_names", "run_id"),
    ("runs", "id"),
)


class LibraryBusy(Exception):
    """The library is being cleared, so it cannot be opened for replay."""


def delete_experiment(db, run_id, experiments_dir):
    """Delete experiment ``run_id`` from the library ``db`` and prune its raw copy.

    All of its rows in ``runs``, ``participants``, ``events`` and
    ``experiment_names`` go in one transaction. Raises
    ``experiment_names.UnknownExperiment`` for an unknown ID, changing nothing.
    After the commit, raw copies under ``experiments_dir/runs/`` are pruned (see
    ``prune_raw_copies``), whose ``{"removed": [...], "kept": [...]}`` is returned.
    """
    experiment_names.ensure_table(db)
    try:
        if db.execute("SELECT 1 FROM runs WHERE id=?", (run_id,)).fetchone() is None:
            raise experiment_names.UnknownExperiment(run_id)
        for table, key in _EXPERIMENT_ROWS:
            db.execute(f"DELETE FROM {table} WHERE {key}=?", (run_id,))
        db.commit()
    except BaseException:
        db.rollback()
        raise
    return prune_raw_copies(db, experiments_dir)


def _copy_out_run_ids(database):
    """The experiment IDs in a raw copy, opened read-only; ``None`` if unreadable."""
    if not database.is_file():
        return None
    try:
        connection = sqlite3.connect(f"{database.resolve().as_uri()}?mode=ro", uri=True)
    except sqlite3.Error:
        return None
    try:
        return {row[0] for row in connection.execute("SELECT id FROM runs")}
    except sqlite3.Error:
        return None
    finally:
        connection.close()


def prune_raw_copies(db, experiments_dir):
    """Remove each raw copy that holds no experiment still in the library ``db``.

    Only real folders (not symlinks) directly under ``experiments_dir/runs/``
    whose names are a copy-out timestamp are candidates. Each one's database is
    opened read-only. A folder is removed only when it holds at least one
    experiment and none of them is still in the library. Unreadable, empty,
    symlinked or oddly named folders, and any folder that could not be removed,
    are kept and reported; plain files (such as isolation reports) are ignored. Returns ``{"removed": [...], "kept": [...]}``
    of folder names, sorted.
    """
    removed, kept = [], []
    raw_copies = Path(experiments_dir) / RAW_COPIES
    if not raw_copies.is_dir() or raw_copies.is_symlink():
        return {"removed": removed, "kept": kept}
    library_ids = {row[0] for row in db.execute("SELECT id FROM runs")}
    for folder in sorted(raw_copies.iterdir()):
        if folder.is_symlink():
            kept.append(folder.name)
            continue
        if not folder.is_dir():
            continue
        held = _copy_out_run_ids(folder / RAW_DB_NAME) if _COPY_OUT_NAME.fullmatch(folder.name) else None
        if not held or held & library_ids:
            kept.append(folder.name)
            continue
        try:
            shutil.rmtree(folder)
        except OSError:
            # The experiment is already gone from the library; say the copy stayed.
            kept.append(folder.name)
            continue
        removed.append(folder.name)
    return {"removed": removed, "kept": kept}


def library_files(experiments_dir):
    """The library database and its SQLite sidecar files that exist."""
    experiments_dir = Path(experiments_dir)
    return [
        path for path in (experiments_dir / f"{LIBRARY_NAME}{suffix}" for suffix in ("", *LIBRARY_SIDECARS))
        if os.path.lexists(path)
    ]


def clear_library(experiments_dir):
    """Delete every experiment: remove the library database and the raw-copy folder.

    The unsynced marker, the lock file and the output root are left alone. A
    symlinked raw-copy folder is unlinked, never followed. Returns the paths removed.
    """
    raw_copies = Path(experiments_dir) / RAW_COPIES
    removed = []
    for path in library_files(experiments_dir):
        path.unlink()
        removed.append(path)
    if raw_copies.is_symlink() or raw_copies.is_file():
        raw_copies.unlink()
        removed.append(raw_copies)
    elif raw_copies.is_dir():
        shutil.rmtree(raw_copies)
        removed.append(raw_copies)
    return removed


class _Lock:
    """An advisory ``flock`` on the library lock file, released on close or exit."""

    def __init__(self, fd):
        self._fd = fd

    def release(self):
        if self._fd is not None:
            os.close(self._fd)  # closing the file releases the flock
            self._fd = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.release()


def _lock(experiments_dir, mode):
    """Take ``mode`` on the lock file without waiting; ``None`` when another holder conflicts."""
    fd = os.open(Path(experiments_dir) / LOCK_NAME, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o644)
    try:
        fcntl.flock(fd, mode | fcntl.LOCK_NB)
    except OSError as error:
        os.close(fd)
        if error.errno in (errno.EWOULDBLOCK, errno.EAGAIN):
            return None
        raise
    return _Lock(fd)


@contextmanager
def hold_shared(experiments_dir):
    """Hold the library open for a replay. Any number of replays may hold it at once.

    Raises ``LibraryBusy`` while the library is being cleared. The kernel releases
    the lock when the process exits, so a crashed replay leaves no stale lock.
    """
    lock = _lock(experiments_dir, fcntl.LOCK_SH)
    if lock is None:
        raise LibraryBusy("the library is being cleared; try again when that has finished")
    with lock:
        yield


def try_exclusive(experiments_dir):
    """The exclusive lock that clearing holds, or ``None`` while a replay is open.

    The result is a context manager; leaving it releases the lock.
    """
    return _lock(experiments_dir, fcntl.LOCK_EX)
