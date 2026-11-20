"""Bring experiment results from the stopped VM to the host. Nothing is overwritten.

After every experiment the observer's database is copied out of the VM disk
read-only into its own folder, then merged into one library database that the
replay UI opens.
"""

import json
import shutil
import sqlite3
import subprocess
from pathlib import Path

import experiment_names
from containers.topologies import manager

# Where rootless Podman keeps the observer's named volume inside the guest.
GUEST_DB_PATH = (
    "/home/experiment/.local/share/containers/storage/volumes/"
    "experiment-observer-db/_data/experiments.sqlite"
)
DB_NAME = "experiments.sqlite"
# The topology manager saves container logs in the experiment user's home.
LOGS_NAME = manager.LOG_DIR_NAME
GUEST_LOG_DIR = f"/home/experiment/{LOGS_NAME}"
MISSING_LOGS = manager.MISSING_LOGS
REQUIRED_TOOLS = ("virt-copy-out", "virt-customize")
INSTALL_HINT = (
    "Install the libguestfs tools: 'sudo dnf install guestfs-tools' "
    "or 'sudo apt install libguestfs-tools'."
)
_TABLES = {
    "runs": "id,started,ended,initial,status,topology",
    "participants": "run_id,node_id,instance_id,termination,command_sent,acknowledged,connection_closed",
    "events": "run_id,at,kind,node_id,data",
}


class ResultsError(Exception):
    pass


class ExperimentNeverStarted(ResultsError):
    """The disk holds no observer database, so no experiment ran in the VM."""


def _never_started_message(disk):
    return (
        "The experiment never started in the VM (no observer database on the disk).\n"
        f"See why: virt-log -a {disk} | grep -E 'guest-control|podman' | tail -40"
    )


def require_tools():
    """Fail before the VM is touched when results could not be brought back."""
    missing = [tool for tool in REQUIRED_TOOLS if shutil.which(tool) is None]
    if missing:
        raise ResultsError(f"Missing host tools: {', '.join(missing)}. {INSTALL_HINT}")


def copy_out(disk, dest_dir, runner=None):
    """Copy the observer database out of a stopped VM disk into a new folder.

    ``virt-copy-out`` opens the disk read-only. An existing folder is refused,
    so an earlier experiment can never be overwritten.
    """
    dest_dir = Path(dest_dir)
    tool = shutil.which("virt-copy-out")
    if tool is None:
        raise ResultsError(f"virt-copy-out (libguestfs) was not found. {INSTALL_HINT}")
    if dest_dir.exists():
        raise ResultsError(f"Results folder {dest_dir} already exists; refusing to overwrite it.")
    dest_dir.mkdir(parents=True)
    database = dest_dir / DB_NAME
    try:
        (runner or subprocess.run)(
            [tool, "-a", str(disk), GUEST_DB_PATH, str(dest_dir)],
            check=True, capture_output=True, text=True,
        )
        if not database.is_file():
            raise ExperimentNeverStarted(_never_started_message(disk))
    except (OSError, subprocess.SubprocessError) as error:
        _remove_if_empty(dest_dir)
        detail = (getattr(error, "stderr", "") or str(error)).strip()
        # The observer creates the file when it is constructed, so its absence
        # means it never ran (libguestfs reports the missing path as ENOENT).
        if "No such file or directory" in detail:
            raise ExperimentNeverStarted(_never_started_message(disk)) from error
        raise ResultsError(f"Could not copy results out of {disk}: {detail}") from error
    except ResultsError:
        _remove_if_empty(dest_dir)
        raise
    return database


def copy_logs(disk, dest_dir, runner=None):
    """Copy the container logs the guest saved into ``dest_dir/experiment-logs``.

    The topology manager writes them (plain text, one file per container, plus
    ``missing.txt``) before it removes the containers. Read-only, like
    ``copy_out``. Raises ResultsError when they cannot be copied.
    """
    tool = shutil.which("virt-copy-out")
    if tool is None:
        raise ResultsError(f"virt-copy-out (libguestfs) was not found. {INSTALL_HINT}")
    try:
        (runner or subprocess.run)(
            [tool, "-a", str(disk), GUEST_LOG_DIR, str(dest_dir)],
            check=True, capture_output=True, text=True,
        )
    except (OSError, subprocess.SubprocessError) as error:
        detail = (getattr(error, "stderr", "") or str(error)).strip()
        raise ResultsError(f"Could not copy the container logs out of {disk}: {detail}") from error
    return Path(dest_dir) / LOGS_NAME


def _remove_if_empty(folder):
    try:
        folder.rmdir()
    except OSError:
        pass


def _read_only_uri(path):
    path = Path(path)
    if not path.is_file():
        raise ResultsError(f"Experiment database {path} does not exist.")
    return f"{path.resolve().as_uri()}?mode=ro"


def _table_columns(library, schema, table):
    return {row[1] for row in library.execute(f"PRAGMA {schema}.table_info({table})")}


def _reconcile_columns(library, table, columns):
    """Let databases from before a column was added merge either way round.

    A library created from an older run database gains the missing (nullable)
    column; an older run database supplies NULL for it. Returns the SELECT list.
    """
    wanted = columns.split(",")
    present = _table_columns(library, "main", table)
    for column in wanted:
        if column not in present:
            library.execute(f"ALTER TABLE main.{table} ADD COLUMN {column}")
    source = _table_columns(library, "run", table)
    return ",".join(column if column in source else f"NULL AS {column}" for column in wanted)


def merge_into_library(run_db, library_db, output_root=None):
    """Add the experiments in ``run_db`` that the library does not hold yet.

    Returns the ids that were added. Running it again adds nothing. Rows
    already in the library are never updated or deleted, and ``run_db`` is
    opened read-only. Every run in the library without a name gets its
    default one (see ``experiment_names``), skipping a name whose folder already
    exists under ``output_root``; existing names are kept.
    """
    source = _read_only_uri(run_db)
    library_db = Path(library_db)
    library_db.parent.mkdir(parents=True, exist_ok=True)
    library = sqlite3.connect(library_db, uri=True)
    try:
        library.execute("ATTACH DATABASE ? AS run", (source,))
        with library:
            for (schema,) in library.execute(
                "SELECT sql FROM run.sqlite_master WHERE type='table' AND name IN (?,?,?) "
                "ORDER BY name='runs' DESC",
                tuple(_TABLES),
            ).fetchall():
                library.execute(schema.replace("CREATE TABLE", "CREATE TABLE IF NOT EXISTS", 1))
            selects = {table: _reconcile_columns(library, table, columns)
                       for table, columns in _TABLES.items()}
            new = [row[0] for row in library.execute(
                "SELECT id FROM run.runs WHERE id NOT IN (SELECT id FROM main.runs) ORDER BY started"
            )]
            for run_id in new:
                for table, columns in _TABLES.items():
                    key = "id" if table == "runs" else "run_id"
                    order = " ORDER BY id" if table == "events" else ""
                    library.execute(
                        f"INSERT INTO main.{table}({columns}) "
                        f"SELECT {selects[table]} FROM run.{table} WHERE {key}=?{order}",
                        (run_id,),
                    )
            # Names live apart from the merged tables and are only ever added here.
            experiment_names.name_unnamed_experiments(library, output_root)
        return new
    except sqlite3.Error as error:
        raise ResultsError(f"Could not merge {run_db} into {library_db}: {error}") from error
    finally:
        library.close()


def summarize(database, run_ids):
    """Describe experiments for the command-line summary, without changing the file.

    Each summary's ``infections`` lists who infected whom in the order the observer
    saved it, each with ``at``, the time it was recorded (the start time for a node
    already infected at the start). ``health`` maps every node to its last health.
    """
    try:
        connection = sqlite3.connect(_read_only_uri(database), uri=True)
    except sqlite3.Error as error:
        raise ResultsError(f"Could not read {database}: {error}") from error
    try:
        summaries = []
        for run_id in run_ids:
            status, initial, started = connection.execute(
                "SELECT status,initial,started FROM runs WHERE id=?", (run_id,)
            ).fetchone()
            health = {name: state.get("health") for name, state in json.loads(initial).items()}
            # Who infected whom: nodes already infected at the start, then each
            # later infection in the order the observer saved it.
            infections = [
                {"node": name, "by": state.get("infected_by"), "at": started}
                for name, state in json.loads(initial).items()
                if state.get("health") == "infected"
            ]
            reason = None
            for at, kind, node_id, data in connection.execute(
                "SELECT at,kind,node_id,data FROM events WHERE run_id=? ORDER BY id", (run_id,)
            ):
                if kind in ("state", "join", "online"):
                    state = json.loads(data)
                    if state.get("health") == "infected" and health.get(node_id) != "infected":
                        infections.append(
                            {"node": node_id, "by": state.get("infected_by"), "at": at})
                    health[node_id] = state.get("health")
                elif kind == "ended":
                    reason = json.loads(data).get("reason")
            summaries.append({
                "id": run_id,
                "status": status,
                "reason": reason,
                "nodes": len(health),
                "infected": sum(1 for value in health.values() if value == "infected"),
                "infections": infections,
                "health": health,
            })
        return summaries
    except (sqlite3.Error, TypeError, ValueError) as error:
        raise ResultsError(f"Could not read {database}: {error}") from error
    finally:
        connection.close()
