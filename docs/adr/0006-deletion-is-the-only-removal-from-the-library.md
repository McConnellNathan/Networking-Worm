# Deletion is the only removal from the library

The library merge stays insert-only (ADR 0005): merging never updates or removes an experiment, so syncing the same copy-out twice is harmless and a recorded history is never altered. Experiments still need to leave the library, because test runs, interrupted experiments and abandoned topologies clutter the replay list. Deleting an experiment is therefore a separate, explicit action on one whole experiment: it removes all of that experiment's rows (`runs`, `participants`, `events`, `experiment_names`) in one transaction and never edits what remains. Clearing the library is the same action for every experiment at once. Both are permanent and ask for confirmation first.

A deleted experiment's raw copy (`experiments/runs/<timestamp>/`) is removed too, but only once no experiment still in the library came from it, because a copy-out can hold more than one experiment. Otherwise the next merge of that copy would bring the experiment back. A raw copy that cannot be read is never removed. The analysis output (`output/<slug>/`) is kept.

## Considered Options

- **A trash folder.** Deleted experiments would move aside and could be restored. This needs restore and empty commands, plus rules for when the trash is emptied, and the merge would still have to be taught to ignore trashed experiments.
- **Deleting the analysis output too.** This leaves nothing behind, but snapshots are the user's own exported work, possibly already used in a report, and cannot be regenerated without the history being deleted.
- **Leaving the raw copy.** This is simpler and keeps a manual recovery path, but a later merge of that copy (by hand or after a failed sync) would bring the deleted experiment back silently, and deleting would free no space.
- **Recording deleted IDs so the merge skips them.** This keeps raw copies and still stops re-merges, but it makes the merge consult a deny-list, so it is no longer purely insert-only, and the raw copies grow without bound.

## Consequences

- A kept output folder reserves its slug. Default naming skips a name whose output folder already exists on disk, giving `<name> (2)` and so on, so a new experiment never saves into a deleted experiment's folder. Rename already refused an existing folder.
- Deleting is refused for the experiment the observer is still running or ending, and it needs the observer's control token, like rename and snapshot export.
- Clearing the library refuses while a replay has it open. Replays hold a shared `flock` on `experiments/.library.lock`, and clearing takes it exclusively without waiting. The kernel releases the lock when a process exits, so a crashed replay never blocks clearing.
- Clearing leaves `experiments/unsynced.json` alone: an experiment still waiting on the VM disk arrives in the cleared library at the next sync.
- Two replays may be open at once. When one deletes an experiment, the other shows the change only after it refreshes its list.
