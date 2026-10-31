# Networking Worm

This repository contains our networking worm class project and the experiments we build around it.

## Messaging node

The Python standard-library implementation in [node.py](node.py) connects explicit
peers over loopback and executes source only on request. Python 3.10+ is required.
Start a receiving node first:

```bash
python node.py --node-id node-b --listen-port 6001 --allow-node-id node-a
```

Then connect another node, without submitting any work:

```bash
python node.py --node-id node-a --listen-port 6000 --peer 127.0.0.1:6001
```

Repeat `--peer IP:PORT` and `--allow-node-id ID` for additional peers. An empty
inbound allowlist denies all registrations. Listening defaults to port 6000.
Only literal loopback IPs are accepted. Node IDs are labels, not authentication.
Start listeners before their clients; failed peers are reported without disabling
other connections. There is no automatic reconnection or execution retry.

Work requires an explicit `Node.send_code(peer_id, source)` call or an opt-in
`--demo hello_world`, `--demo fibonacci_10`, or `--demo sum_1_to_10` flag. A demo
sends its literal source once per connected peer and prints the execution status;
worker stdout/stderr appear in the receiving terminal. Both numerical demos print
`55`. Normal startup sends no execution requests. Stop nodes with Ctrl-C or SIGTERM.

`Server` exposes `max_clients` (16), `handshake_timeout` (2 seconds),
`socket_timeout` (10 seconds per incoming frame, including idle time),
`execution_timeout` (5 seconds), `cleanup_timeout` (2 seconds), and
`shutdown_timeout` (4 seconds for thread joins). Pending handshakes count toward
the connection limit. `Client(timeout=10)` serializes requests and invalidates
its connection after transport or correlation failures. Call `connect()` explicitly
to use a fresh connection. Shorter response deadlines can leave an uncertain
execution outcome. Valid execution failures keep the connection usable.

Submitted source runs in a fresh isolated Python interpreter with the server user's
permissions. **This is not a security sandbox.** POSIX process groups clean up
workers and descendants, but do not contain code that deliberately escapes them.
Actual experiments, including loopback experiments and demos used in an experiment,
require independently verified isolation. The development container uses host
networking; loopback validation does not establish isolation. This implementation
does not provision isolation or enable cross-machine experiments.

See the [implementation plan](plan/messaging-implimentation.md) for the protocol
contract and [test guide](tests/README.md) for focused and opt-in local checks.

## Observer and experiment replay

The observer is an explicitly started, **loopback-only** monitor for the benign
infection-state demonstration. It does not scan, exploit, forward code, or
automatically spread infections. Start it before the nodes:

```bash
python observer.py --db experiments.sqlite --report-port 7000 --http-port 7001
```

Then add `--observer 127.0.0.1:7000` to each node command:

```bash
python node.py --node-id node-b --listen-port 6001 \
  --allow-node-id node-a --observer 127.0.0.1:7000
python node.py --node-id node-a --listen-port 6000 \
  --peer 127.0.0.1:6001 --observer 127.0.0.1:7000
```

Open **http://127.0.0.1:7001/** for the live directed graph and experiment
controls. The graph shows handshaken outbound peers, current health, last
contact, and offline state. Benign infection changes are explicit:
`Node.send_infection(peer_id)` sets the receiving node's simulated
health to `infected`; normal code requests never change that state.
A failed request or idle no-op ping removes its outbound edge. An explicit
`Node.reconnect_peer((host, port))` retries only a previously configured endpoint.
Reporter reconnections send complete state snapshots and do not interrupt peer
messaging.

Starting an experiment requires at least one registered node and five seconds
without a new node joining. Each selected node must acknowledge `StartRun`
before the run becomes active. Missing or rejected acknowledgements abort the
start. Nodes arriving later also acknowledge before joining the saved timeline.
Ending sends `Terminate` to every connected node, including late
arrivals. Node processes receive a stop request and clean up their own resources.
A command acknowledgement or closed observer socket **does not prove process
exit**; the dashboard reports those observations separately.

The observer saves runs, initial snapshots, and ordered events in SQLite for
playback after restart. Choose a saved run to play, pause, change speed, or scrub
through the reconstructed graph. If an observer stops during a run, that run is
marked `interrupted` instead of silently resumed; known participants
that reconnect receive termination.

This prototype is strictly localhost. Node IDs are admission labels, **not
authentication**, and the HTTP control endpoint has no login. Use it only within
an authorized, isolated test environment. The observer does not verify VM,
container, or network containment, and does not establish a safe boundary for
remote Python execution. Future topology controllers must verify the connected
node roster and isolation before an actual propagation experiment.

See [observer/replay plan](plan/observer-experiment-replay.md) and
[tests](tests/README.md) for behavior and verification coverage.

## Team GitHub Workflow

We will use **GitHub Issues** to track work and **Pull Requests (PRs)** to review changes before they are added to `main`.

The general workflow is:

```text
Pick an Issue
    ↓
Assign yourself
    ↓
Update your local main branch
    ↓
Create a branch for the Issue
    ↓
Make changes locally
    ↓
Commit your changes
    ↓
Push your branch to GitHub
    ↓
Open a Pull Request into main
    ↓
At least one teammate reviews it
    ↓
Squash merge the PR
    ↓
Issue is closed and branch is deleted
```

### Important Team Rules

1. **Do not work directly on `main`.**
2. **One Issue should normally correspond to one branch and one Pull Request.**
3. **Do not merge your own PR until at least one other teammate has reviewed it.**
4. **Use squash merging when merging a PR into `main`.**
5. Keep branches focused on the Issue they are meant to solve. Avoid unrelated changes in the same PR.
6. Before creating a new branch, make sure your local `main` is up to date.

> GitHub Free does not enforce all of these rules for our private repository, so we are responsible for following them as a team.

---

## 1. First-Time Setup

### Clone the repository

You only need to clone the repository once on each computer you use.

Using SSH:

```bash
git clone git@github.com:McConnellNathan/Networking-Worm.git
cd Networking-Worm
```

Or using HTTPS:

```bash
git clone https://github.com/McConnellNathan/Networking-Worm.git
cd Networking-Worm
```

Cloning downloads the repository and its Git history to your computer.

### Configure your Git name and email

If Git is not already configured on your computer:

```bash
git config --global user.name "Your Name"
git config --global user.email "your-email@example.com"
```

These values identify who created each commit.

You can check your configuration with:

```bash
git config --global --list
```

---

## 2. Pick and Assign Yourself an Issue

Before starting work, go to the **Issues** tab on GitHub.

Choose an Issue that is ready to work on and read its description carefully.

On the right side of the Issue page, find **Assignees** and assign yourself. This tells the rest of the team that you are currently working on that task.

Also pay attention to its labels. We use labels such as:

```text
type: feature
type: bug
type: experiment
type: docs
type: test
type: chore
type: refactor

priority: high
priority: medium
priority: low

status: blocked
status: needs-discussion
```

If an Issue is marked `status: blocked`, do not begin it until the blocker has been resolved.

---

## 3. Update Your Local `main` Branch

Before creating a branch, make sure your computer has the newest version of `main`.

```bash
git switch main
git pull origin main
```

`git switch main` moves you onto your local `main` branch.

`git pull origin main` downloads the newest changes from GitHub and updates your local copy.

It is a good habit to run:

```bash
git status
```

before switching branches or beginning new work. Ideally, Git should report that your working tree is clean.

---

## 4. Create a Branch for the Issue

### Why do we create branches?

A branch gives you an isolated place to work without changing `main`.

This means:

- unfinished code does not break the shared project;
- multiple people can work on different tasks at the same time;
- your changes can be reviewed before they are merged;
- the Pull Request clearly shows which changes belong to a particular Issue.

Our branch naming format is:

```text
TYPE/ISSUE-NUMBER-short-description
```

Examples:

```text
feature/12-node-discovery
bugfix/18-port-scan-timeout
experiment/23-firewall-topology
docs/27-update-methodology
test/31-propagation-tests
chore/35-update-dependencies
refactor/42-network-scanner
```

Create your branch from the updated `main` branch:

```bash
git switch -c feature/12-node-discovery
```

Replace the example branch name with the appropriate type, Issue number, and short description.

The `-c` means **create a new branch and switch to it**.

You can check which branch you are currently on with:

```bash
git branch
```

The branch with `*` next to it is your current branch.

---

## 5. Make Changes Locally

Now edit the code, documentation, tests, experiment configuration, or other files needed for your Issue.

While working, use:

```bash
git status
```

to see which files have changed.

You can also inspect your actual changes with:

```bash
git diff
```

Nothing is uploaded to GitHub automatically. At this point your changes exist only on your computer.

---

## 6. Commit Your Changes Locally

A **commit** is a saved checkpoint in the Git history.

First, inspect your changes:

```bash
git status
```

Then stage the files you want included in the commit.

To stage a specific file:

```bash
git add path/to/file
```

To stage all current changes:

```bash
git add .
```

Check what is staged:

```bash
git status
```

Then create the commit:

```bash
git commit -m "Implement node discovery"
```

Use a short message that describes what the commit does.

For example:

```bash
git commit -m "Add container network configuration"
git commit -m "Fix peer discovery timeout"
git commit -m "Add firewall propagation experiment"
```

### Local commit vs. push

This is an important distinction:

```text
git commit
```

saves the change **locally on your computer**.

```text
git push
```

uploads those commits to **GitHub**.

You can make several local commits before pushing if that makes sense for your work.

---

## 7. Push Your Branch to GitHub

The first time you push a new branch, run:

```bash
git push -u origin feature/12-node-discovery
```

Use your actual branch name instead of the example.

The `-u` connects your local branch to the matching branch on GitHub.

After that first push, future commits on the same branch can normally be uploaded with simply:

```bash
git push
```

A common work cycle is therefore:

```bash
# Edit files

git status
git add .
git commit -m "Describe the change"
git push
```

You can repeat that cycle as many times as needed while working on the Issue.

---

## 8. Open a Pull Request

Once the branch is pushed to GitHub and your work is ready for review:

1. Open the repository on GitHub.
2. GitHub will often show a **Compare & pull request** button for your recently pushed branch. Click it.
3. Make sure the PR is configured as:

```text
base: main  ←  compare: your-feature-branch
```

For example:

```text
main ← feature/12-node-discovery
```

4. Give the PR a clear title.
5. Explain what changed and how you tested it.
6. Link the PR to its Issue by writing:

```text
Closes #12
```

Replace `12` with the correct Issue number.

When the PR is merged, GitHub will automatically close the linked Issue.

### Recommended PR description

```markdown
## Related Issue

Closes #12

## Summary

Explain what this PR changes and why.

## Testing

Explain how you tested or verified the change.

## Notes

Anything reviewers should know.
```

Finally, request a review from at least one teammate.

---

## 9. Respond to PR Review Feedback

A reviewer may approve the PR immediately or request changes.

If changes are requested, continue working on the **same branch**. You do not need to create another branch or another PR.

Make the changes locally, then:

```bash
git add .
git commit -m "Address PR review feedback"
git push
```

The existing Pull Request updates automatically when you push new commits to its branch.

Once the requested changes are complete, ask the reviewer to look again.

---

## 10. If `main` Changed While You Were Working

Other PRs may be merged while you are working on your branch. If your branch needs the newest changes from `main`, update it before finishing your PR.

First make sure your current work is committed. Then:

```bash
git switch main
git pull origin main
git switch feature/12-node-discovery
git merge main
```

Again, replace the example branch name with your own.

If there are no conflicts, Git will merge the newest `main` changes into your branch.

Then push the updated branch:

```bash
git push
```

### Merge conflicts

A merge conflict means Git found two changes that it cannot safely combine automatically.

Git will mark the conflicted files. Open them, decide which code should remain, save the corrected files, and then run:

```bash
git add .
git commit
```

Then:

```bash
git push
```

If you are unsure how to resolve a conflict, ask another teammate before deleting or overwriting code.

---

## 11. Merge the Pull Request

Before merging:

- the work should be complete;
- the PR should correspond to its Issue;
- another teammate should have reviewed the changes;
- requested changes should be addressed;
- tests or experiments relevant to the change should pass.

Use **Squash and merge** when merging into `main`.

Squash merging combines the commits from the feature branch into one clean commit on `main`.

For example, your feature branch might contain:

```text
Add scanner
Fix scanner timeout
Fix typo
Add scanner tests
Address review feedback
```

but `main` receives one commit such as:

```text
Implement node discovery (#12)
```

This keeps the history of `main` easier to read.

Do not merge your own PR until at least one teammate has reviewed it.

---

## 12. Clean Up After a PR Is Merged

After your PR has been merged, update your local repository:

```bash
git switch main
git pull origin main
```

You can then delete your old local feature branch:

```bash
git branch -d feature/12-node-discovery
```

The remote branch can also be deleted after merging. GitHub may offer a **Delete branch** button directly on the merged PR page.

Your next task starts again from the updated `main` branch.

---

## Quick Reference

Starting a new Issue:

```bash
git switch main
git pull origin main
git switch -c feature/12-node-discovery
```

Saving work:

```bash
git status
git add .
git commit -m "Describe the change"
```

First push of a branch:

```bash
git push -u origin feature/12-node-discovery
```

Later pushes:

```bash
git push
```

After your PR is merged:

```bash
git switch main
git pull origin main
git branch -d feature/12-node-discovery
```

## When in Doubt

Before running a Git command you do not understand, especially one involving `--force`, resetting commits, deleting branches, or resolving merge conflicts, ask a teammate first.

In particular, **do not force-push to `main`**.
