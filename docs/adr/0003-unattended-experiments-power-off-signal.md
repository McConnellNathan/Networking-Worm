# Experiments run unattended; VM power-off is the completion signal; viewing is replay-only

In experiment mode the VM has zero network interfaces, so the host cannot reach the observer UI and nobody can click "start". We therefore made the experiment run itself: the guest starts the topology at boot, the observer starts the experiment when every expected node and link is up, ends it when all nodes are infected or the duration passes, and the guest then removes every container and powers the VM off. The host treats power-off as "finished", copies the database out of the stopped disk read-only, and merges it into one library that the replay UI opens.

## Considered Options

- **A live channel to the host (virtio-serial or similar).** Would allow a live view, but it is a new path out of the isolated VM that would need its own containment argument. Not designed; out of scope.
- **A host-only network interface for the UI.** Rejected: it breaks the zero-interface rule that isolation verification depends on.
- **Polling a guest agent for completion.** Rejected for the same reason: power state is already visible to libvirt with no channel into the guest.

## Consequences

- Every experiment starts by restoring the VM disk from the gold snapshot. Changing messaging or infection code therefore means re-provisioning and taking a new gold snapshot.
- A provisioned VM runs one experiment and powers off at every boot in experiment mode. The boot-time isolation gate still decides whether anything may start.
- The host refuses to reset the VM while an earlier experiment's results are still on its disk, unless told to discard them.
