"""Experiment names: unique, renamable labels kept apart from the merged tables.

The library merge (``containment/host/results.py``) only ever inserts recorded
experiments, so a name that people can edit cannot live in ``runs``. It lives in its own
``experiment_names`` table, which the merge never copies between databases.
"""

import os
import re
import sqlite3
from datetime import datetime
from pathlib import Path

MAX_NAME_LENGTH = 120
# The output root's folder for experiment comparisons; no experiment's name may give that folder.
COMPARISONS_FOLDER = "comparisons"


class NameRejected(Exception):
    """The name is empty, too long, taken, or its output folder is taken."""


class UnknownExperiment(Exception):
    """No experiment has the given ID."""


class OutputFolderError(Exception):
    """The output folder could not be moved; the message says what was left where."""


def default_output_root():
    """``./output`` under the current directory, resolved when called.

    Analysis output lives here, one folder per experiment name. The observer
    and the post-experiment sync share this one default.
    """
    return Path.cwd() / "output"


def ensure_table(db):
    """Create the ``experiment_names`` table in ``db`` (an open sqlite3 connection)."""
    db.execute(
        "CREATE TABLE IF NOT EXISTS experiment_names "
        "(run_id TEXT PRIMARY KEY, name TEXT UNIQUE NOT NULL)"
    )


def default_name(topology, started):
    """``<topology> <YYYY-MM-DD HH:MM:SS>`` in local time; ``unknown`` without a topology."""
    return f"{topology or 'unknown'} {datetime.fromtimestamp(started):%Y-%m-%d %H:%M:%S}"


def _slug_holders(db, slug):
    """The IDs of every experiment whose name gives the output folder ``slug``."""
    return {
        run_id
        for run_id, name in db.execute("SELECT run_id,name FROM experiment_names")
        if slugify(name) == slug
    }


def _unused(db, base, output_root=None):
    """``base``, or ``base (2)``, ``base (3)``... whichever no experiment holds yet.

    A name is held when an experiment has it or has a name with the same output
    folder, or when that folder already exists under ``output_root`` (a deleted
    experiment's kept analysis output reserves its folder).
    """
    name, number = base, 1
    while db.execute(
        "SELECT 1 FROM experiment_names WHERE name=?", (name,)
    ).fetchone() or _slug_holders(db, slugify(name)) or slugify(name) == COMPARISONS_FOLDER or (
        output_root is not None and os.path.lexists(Path(output_root) / slugify(name))
    ):
        number += 1
        name = f"{base} ({number})"
    return name


def _assign_default(db, run_id, topology, started, output_root=None):
    """Store and return the default name for ``run_id``; the caller commits."""
    name = _unused(db, default_name(topology, started), output_root)
    db.execute("INSERT INTO experiment_names(run_id,name) VALUES (?,?)", (run_id, name))
    return name


def name_unnamed_experiments(db, output_root=None):
    """Give every experiment without a name its default one, oldest first.

    A default name whose folder already exists under ``output_root`` is skipped
    for the next free one. Existing names are never changed, so calling it again
    does nothing.
    """
    ensure_table(db)
    unnamed = db.execute(
        "SELECT id,topology,started FROM runs "
        "WHERE id NOT IN (SELECT run_id FROM experiment_names) ORDER BY started, id"
    ).fetchall()
    for run_id, topology, started in unnamed:
        _assign_default(db, run_id, topology, started, output_root)


def slugify(name):
    """The folder name for an experiment's outputs: lowercase letters, digits and '-'."""
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "experiment"


def rename(db, run_id, name, output_root):
    """Rename experiment ``run_id`` and move ``output_root/<old slug>/`` along with it.

    ``name`` is stripped of surrounding whitespace. Raises ``TypeError`` for a
    name that is not a string, ``UnknownExperiment`` for an unknown ID,
    ``NameRejected`` for an empty, over-long or taken name (or one whose
    output folder belongs to another name or is ``COMPARISONS_FOLDER``), and ``OutputFolderError`` when the
    folder cannot be moved. On any error the name and the folder are both left
    as they were. Returns the stored name.
    """
    if not isinstance(name, str):
        raise TypeError("name must be a string")
    name = name.strip()
    if not name:
        raise NameRejected("the name is empty")
    if len(name) > MAX_NAME_LENGTH:
        raise NameRejected(f"the name is longer than {MAX_NAME_LENGTH} characters")
    if slugify(name) == COMPARISONS_FOLDER:
        raise NameRejected(f"the output folder {COMPARISONS_FOLDER!r} is kept for experiment comparisons")
    if db.execute("SELECT 1 FROM runs WHERE id=?", (run_id,)).fetchone() is None:
        raise UnknownExperiment(run_id)
    holder = db.execute("SELECT run_id FROM experiment_names WHERE name=?", (name,)).fetchone()
    if holder is not None and holder[0] != run_id:
        raise NameRejected(f"the name {name!r} is already used by another experiment")
    row = db.execute("SELECT name FROM experiment_names WHERE run_id=?", (run_id,)).fetchone()
    output_root = Path(output_root)
    old_folder = output_root / slugify(row[0]) if row else None
    new_folder = output_root / slugify(name)
    if _slug_holders(db, slugify(name)) - {run_id}:
        raise NameRejected(
            f"the output folder {new_folder} belongs to another experiment's name; "
            "choose a name that differs in more than case or punctuation"
        )
    if new_folder != old_folder and os.path.lexists(new_folder):
        raise NameRejected(
            f"the output folder {new_folder} already belongs to another name; "
            "choose a name that differs in more than case or punctuation"
        )
    move = old_folder is not None and new_folder != old_folder and os.path.lexists(old_folder)
    try:
        db.execute(
            "INSERT INTO experiment_names(run_id,name) VALUES (?,?) "
            "ON CONFLICT(run_id) DO UPDATE SET name=excluded.name",
            (run_id, name),
        )
        if move:
            try:
                os.rename(old_folder, new_folder)
            except OSError as error:
                raise OutputFolderError(
                    f"not renamed: could not move {old_folder} to {new_folder}: {error}"
                ) from error
        try:
            db.commit()
        except sqlite3.Error as error:
            if move:
                try:
                    os.rename(new_folder, old_folder)
                except OSError as undo_error:
                    raise OutputFolderError(
                        f"not renamed, but the output folder was left at {new_folder}: "
                        f"saving the name failed ({error}) and moving the folder back "
                        f"failed ({undo_error})"
                    ) from error
            raise
    except BaseException:
        db.rollback()
        raise
    return name


def output_folder(db, run_id, output_root):
    """The folder that holds experiment ``run_id``'s analysis outputs.

    An experiment without a name is first given its default one (skipping any
    whose folder already exists), which is committed. Raises ``UnknownExperiment`` for an unknown ID and
    ``NameRejected`` when another experiment's name gives the same folder
    (possible only for names stored before folders had to differ). The folder is
    not created.
    """
    ensure_table(db)
    row = db.execute(
        "SELECT runs.topology,runs.started,experiment_names.name FROM runs "
        "LEFT JOIN experiment_names ON experiment_names.run_id=runs.id WHERE runs.id=?",
        (run_id,),
    ).fetchone()
    if row is None:
        raise UnknownExperiment(run_id)
    topology, started, name = row
    if name is None:
        try:
            name = _assign_default(db, run_id, topology, started, output_root)
            db.commit()
        except BaseException:
            db.rollback()
            raise
    slug = slugify(name)
    if _slug_holders(db, slug) - {run_id}:
        raise NameRejected(
            f"another experiment's name also gives the output folder {slug!r}; "
            "rename one of them first"
        )
    return name, Path(output_root) / slug
