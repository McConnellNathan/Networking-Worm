# Experiment names live outside the insert-only merged tables

The library merge (`merge_into_library`) is deliberately insert-only: an experiment already in `library.sqlite` is never updated or deleted, so merging the same copied-out database twice is harmless and a recorded history can never be altered by a later sync. Experiment names must be editable, so they cannot be a column of the merged `runs` table. They live in their own `experiment_names(run_id PRIMARY KEY, name UNIQUE NOT NULL)` table in the library. The host owns it, the merge never copies it between databases, and the merge only ever adds a default name for an experiment that has none. The `topology` an experiment ran on is part of its recorded history and never changes, so it *is* a merged column of `runs`.

## Considered Options

- **A `name` column on `runs`, updated on rename.** This is the obvious design, but it breaks the insert-only rule. A re-merge would then have to choose between overwriting a rename and skipping the row, and the replay library would hold a mix of recorded and edited data in one table.
- **Names generated from the topology and start time, never stored.** No new table is needed, but names could not be renamed or be guaranteed unique, and #42 requires both.
- **Names in a separate file next to the library (JSON or TOML).** This keeps SQLite untouched, but the name check and its uniqueness would no longer share a transaction with the database, and the replay API would have two stores to keep in step.

## Consequences

- A rename is a single row update and never touches recorded history. The output folder `./output/<slug>/` moves in the same operation, and a failed move rolls the name back.
- Each output folder belongs to exactly one experiment. Rename and default naming refuse a name whose slug matches another experiment's, whether or not that folder exists yet, and saving into a folder (snapshots) refuses if two older names already share a slug.
- Readers join `runs` to `experiment_names`. An experiment that has not been through a merge since this change has no name until the next merge assigns its default.
- Run databases inside the VM also contain an empty `experiment_names` table, because the observer's store creates it. It is never merged and never filled there.
