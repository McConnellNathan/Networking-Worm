# Networking-Worm — Coding Agent Instructions

## 1. Project Overview

Networking-Worm is an academic networking project designed to study benign worm-like propagation behavior and containment strategies in a controlled, isolated virtual environment.

The project aims to compare networking architectures, propagation characteristics, segmentation strategies, and containment mechanisms through reproducible experiments.

**Primary technologies:**
- Python for orchestration, configuration, validation, and experimental logic.
- KVM/QEMU and libvirt for virtual machine management.
- Fedora Server as the experiment VM.
- Rootless Podman for containerized experiment nodes.
- TOML for VM configuration.
- Git and GitHub for collaborative development.

Before making architectural changes, inspect the existing source code, READMEs, configuration files, and relevant project requirements. Do not assume planned functionality has already been implemented.


## 2. Architecture and Design Principles

### Modularity

- Prefer small, focused Python modules with clearly defined responsibilities.
- Separate configuration loading, validation, VM lifecycle management, experiment orchestration, and analysis.
- Avoid duplicated configuration values and unnecessary coupling.
- Use dependency injection where it improves testability.
- Prefer Python standard-library functionality unless a dependency provides meaningful value.
- Preserve existing public interfaces unless a change is necessary and its impact is understood.

### Configuration

- Treat `containment/config/vm.toml` as the canonical VM configuration when present.
- Do not duplicate VM configuration constants across modules.
- Validate configuration values before performing operations.
- Resolve project file paths independently of the current working directory.
- Support configuration injection where useful for unit tests.
- Report invalid configuration clearly rather than silently substituting unsafe defaults.

### Reliability

- Favor explicit failure handling and meaningful exception types.
- Preserve original exceptions through exception chaining where appropriate.
- Ensure acquired resources are released, even on failure.
- Avoid masking unexpected programming errors with broad exception handlers.
- Keep operations idempotent when possible.
- Never report success for partially completed or unverified operations.

## 3. Containment and Safety Requirements

The experiment must remain confined to an explicitly authorized, isolated environment.

### Network isolation

- Experiment networks must not connect to the public Internet, host LAN, or other unauthorized networks.
- Keep provisioning/setup networking separate from experiment networking.
- Never enable NAT, bridging, forwarding, or external network interfaces for propagation experiments.
- Never disable, bypass, or weaken containment checks to make an experiment work.
- Require isolation verification before allowing an experiment to run.
- Fail closed when network isolation cannot be verified.

### Experimental behavior

- Propagation behavior must be benign and restricted to explicitly allowlisted experimental nodes.
- Executable transfer is permitted only for precompiled benign artifacts whose SHA-256 digests are independently approved by a trusted controller, between explicitly authorized, mutually authenticated experiment nodes after isolation verification. Incoming manifests, observer controls, CLI flags, and environment variables cannot grant approval. Until those prerequisites exist, keep real artifact transfer/execution disabled and use synthetic bytes and mocked artifact launches for tests.
- Do not introduce exploitation, credential theft, persistence, arbitrary executable transfer, arbitrary scanning, or uncontrolled propagation. Never send compiled files, transfer chunks, or local artifact paths to the observer.
- Do not target external hosts or systems.
- Keep experimental actions deterministic and measurable where practical.
- Do not execute an experiment automatically during code review, testing, or debugging.

### Host operations

- Never start, stop, create, redefine, or destroy a real VM unless the user explicitly authorizes that action.
- Never change host networking, firewalls, libvirt configuration, or privileged system settings without authorization.
- Prefer mocked or read-only checks when developing and testing host-management functionality.
- Treat changes involving `sudo`, privileged networking, or VM disk deletion as requiring explicit approval.

### Where commands run

- Agents edit and run unit tests inside the devcontainer. The user runs the `make` targets (`setup`, `provision`, `experiment`, `replays`) from a terminal on the Fedora host.
- Describe what a `make` target does from the host's side: it prompts for sudo, uses host Podman, and opens the host browser. For a real run, hand the user the commands, or a step-by-step script saved in `plan/`.
- The repo is bind-mounted, so the host runs the agent's edits straight away.
- The devcontainer shares the host network (`--network=host`). Its ports, and VS Code port forwards, can collide with host ports such as the observer's 7000 and 7001.

## 4. Git and Collaboration Rules

**All work must remain local unless explicitly authorized otherwise.**

- Work on the currently checked-out branch.
- Do not create or switch branches without permission.
- Do not commit changes unless requested.
- Do not push to GitHub unless requested.
- Do not create pull requests unless requested.
- Do not merge or rebase branches unless requested.
- Do not modify remote repository state without explicit authorization.
- Do not discard or overwrite existing uncommitted changes.

Read-only Git operations such as `git status`, `git diff`, `git log`, and `git show` are allowed.

When reviewing another contributor's code:
- Distinguish correctness problems from stylistic preferences.
- Prioritize unmet requirements, regressions, unsafe behavior, and integration problems.
- Reference relevant files and lines when possible.
- Do not modify code during a review-only task.
- Do not post review comments to GitHub unless requested.

## 5. Development Workflow

For implementation requests:

1. **Understand** — Inspect relevant requirements, existing code, and dependencies.
2. **Plan** — Identify the smallest reasonable change and any integration risks.
3. **Implement** — Modify only necessary files while preserving existing behavior.
4. **Test** — Execute appropriate safe tests, using mocks for system dependencies.
5. **Document** — Update docstrings and relevant documentation.
6. **Verify** — Review the final diff and check for regressions.
7. **Report** — Summarize changes, test results, and unresolved concerns.

For debugging requests:

1. Reproduce the problem when safe and practical.
2. Identify the root cause rather than guessing.
3. Propose or implement the smallest effective correction.
4. Add a regression test when appropriate.
5. Verify the fix and explain the failure mechanism.

For code reviews, perform analysis without modifying files unless explicitly requested.

## 6. Completion Requirements

When completing a coding task, provide:

- **Changes:** Files modified and the purpose of each change.
- **Requirements:** Which requested requirements were satisfied.
- **Testing:** Commands executed and whether they passed.
- **Limitations:** Anything not tested, incomplete, or requiring integration.
- **Git status:** Any uncommitted changes remaining in the working tree.

Never claim tests passed if they were not executed.

Never treat a mocked test as proof of real VM isolation.

Never commit, push, merge, or create a PR as part of task completion unless explicitly instructed.

## 7. Engineering Priorities

When making trade-offs, prioritize:

1. Safety and containment.
2. Correctness and requirements compliance.
3. Testability and reliability.
4. Maintainability and architectural consistency.
5. Clear documentation.
6. Simplicity and readability.
7. Performance optimization when justified by measurements.

Prefer well-tested, understandable implementations over unnecessary abstraction or premature optimization.
