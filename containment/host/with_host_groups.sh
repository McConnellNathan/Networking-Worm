#!/usr/bin/env bash
# Run a command with the libvirt and kvm groups active.
#
# setup_host.py adds the user to these groups, but a login session only picks
# up new groups after logging out and back in. sg(1) starts a process with one
# extra group, so this script re-runs itself under sg once per group the user
# belongs to (per /etc/group) that is not yet active, then runs the command.
#
# - Groups the user is not a member of are skipped: sg would prompt for a
#   group password. The wrapped command then fails with its own clear error.
# - Each group is tried at most once (HOST_GROUPS_TRIED), so an sg that does
#   not activate a group cannot loop.
# - The command's exit status is preserved; it is exec'd, not run in a subshell.
#
# Usage: with_host_groups.sh COMMAND [ARG...]
set -euo pipefail

if (( $# == 0 )); then
    echo "usage: ${0##*/} COMMAND [ARG...]" >&2
    exit 2
fi

if command -v sg >/dev/null 2>&1; then
    user=$(id -un)
    active=" $(id -Gn) "
    member=" $(id -Gn "$user" 2>/dev/null || true) "
    tried=" ${HOST_GROUPS_TRIED:-} "

    for group in libvirt kvm; do
        if [[ $active != *" $group "* && $member == *" $group "* && $tried != *" $group "* ]]; then
            export HOST_GROUPS_TRIED="${HOST_GROUPS_TRIED:-} $group"
            # sg -c hands one string to /bin/sh, so quote every argument.
            exec sg "$group" -c "$(printf '%q ' bash "${BASH_SOURCE[0]}" "$@")"
        fi
    done
fi

unset HOST_GROUPS_TRIED
exec "$@"
