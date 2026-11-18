"""Run with_host_groups.sh against fake `id` and `sg`; real groups are never changed.

The fake `id` reports groups from environment variables, and the fake `sg`
records each call and "activates" the group by appending it to ACTIVE_GROUPS
before running its -c command, which is how real sg behaves for our purposes.
"""

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "containment" / "host" / "with_host_groups.sh"

FAKE_ID = """#!/usr/bin/env bash
case "$*" in
  -un) echo fixture-user ;;
  -Gn) echo "$ACTIVE_GROUPS" ;;
  "-Gn fixture-user") echo "$MEMBER_GROUPS" ;;
  *) echo "unexpected id args: $*" >&2; exit 2 ;;
esac
"""

# Logs the group, then runs the command with that group active (unless
# SG_NOOP is set, simulating an sg that fails to activate the group).
FAKE_SG = """#!/usr/bin/env bash
echo "$1" >> "$SG_LOG"
[[ $2 == -c ]] || exit 2
[[ -n ${SG_NOOP:-} ]] || export ACTIVE_GROUPS="$ACTIVE_GROUPS $1"
exec /bin/sh -c "$3"
"""

# Stands in for the wrapped command: prints its args and the active groups.
REPORT = """#!/usr/bin/env bash
printf 'args=%s\\n' "$*"
printf 'groups=%s\\n' "$ACTIVE_GROUPS"
"""


class WithHostGroupsTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.bin = self.root / "bin"
        self.bin.mkdir()
        for name, body in (("id", FAKE_ID), ("sg", FAKE_SG), ("report", REPORT)):
            path = self.bin / name
            path.write_text(body)
            path.chmod(0o755)
        self.sg_log = self.root / "sg.log"
        self.env = {
            "PATH": f"{self.bin}:{os.path.dirname(shutil.which('bash'))}:/usr/bin:/bin",
            "SG_LOG": str(self.sg_log),
        }

    def run_wrapper(self, *args, active, member, **extra_env):
        env = self.env | {"ACTIVE_GROUPS": active, "MEMBER_GROUPS": member} | extra_env
        return subprocess.run(
            ["bash", str(SCRIPT), *args],
            env=env, capture_output=True, text=True, timeout=10, check=False,
        )

    def sg_calls(self):
        return self.sg_log.read_text().split() if self.sg_log.exists() else []

    def test_groups_already_active_runs_command_directly(self):
        result = self.run_wrapper("report", "a", active="me libvirt kvm", member="me libvirt kvm")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("args=a", result.stdout)
        self.assertEqual(self.sg_calls(), [])

    def test_new_memberships_are_activated_with_sg(self):
        result = self.run_wrapper("report", "x", active="me", member="me libvirt kvm")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.sg_calls(), ["libvirt", "kvm"])
        self.assertIn("groups=me libvirt kvm", result.stdout)

    def test_arguments_with_spaces_and_quotes_survive_sg(self):
        result = self.run_wrapper(
            "report", "two words", "it's", "$HOME", active="me", member="me libvirt"
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("args=two words it's $HOME", result.stdout)

    def test_groups_user_does_not_belong_to_are_never_requested(self):
        # sg would prompt for a group password, so skip non-memberships.
        result = self.run_wrapper("report", active="me", member="me kvm")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.sg_calls(), ["kvm"])

    def test_sg_that_does_not_activate_a_group_cannot_loop(self):
        result = self.run_wrapper("report", active="me", member="me libvirt kvm", SG_NOOP="1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.sg_calls(), ["libvirt", "kvm"])

    def test_command_exit_status_is_preserved(self):
        result = self.run_wrapper("false", active="me", member="me libvirt")
        self.assertNotEqual(result.returncode, 0)

    def test_missing_command_is_a_usage_error(self):
        result = self.run_wrapper(active="me", member="me")
        self.assertEqual(result.returncode, 2)
        self.assertIn("usage", result.stderr)


if __name__ == "__main__":
    unittest.main()
