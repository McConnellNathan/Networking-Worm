"""Unit tests validating container image definition and security constraints.

These tests ensure the experiment-node image meets all Issue #11 safety and reproducibility
invariants:
1. Pinned base image (no mutable :latest tags).
2. Unprivileged in-container execution (USER nodeuser).
3. Inclusion of required Python and diagnostic networking utilities.
4. Presence of experiment log directory and volume.
5. Strict absence of prohibited options (EXPOSE, sudo, sshd).
6. Executable entrypoint and environment templates.
"""

import os
import re
import stat
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
CONTAINER_DIR = REPO_ROOT / "containers"
NODE_DIR = CONTAINER_DIR / "node"
CONTAINERFILE = NODE_DIR / "Containerfile"
ENTRYPOINT = NODE_DIR / "entrypoint.sh"
ENV_EXAMPLE = CONTAINER_DIR / "config" / "node.env.example"


class ContainerfileTests(unittest.TestCase):
    def setUp(self):
        self.assertTrue(CONTAINERFILE.exists(), f"Missing {CONTAINERFILE}")
        self.content = CONTAINERFILE.read_text(encoding="utf-8")
        self.lines = [line.strip() for line in self.content.splitlines()]

    def test_pinned_base_image(self):
        from_lines = [l for l in self.lines if l.startswith("FROM ")]
        self.assertEqual(len(from_lines), 1, "Expected exactly one FROM directive")
        from_image = from_lines[0].split()[1]
        self.assertNotIn(":latest", from_image, "Base image must not use mutable :latest tag")
        self.assertRegex(
            from_image,
            r"^docker\.io/library/alpine:\d+\.\d+\.\d+$",
            "Base image should be a pinned release of Alpine (e.g., alpine:3.20.3)",
        )

    def test_non_root_user_configured_and_active(self):
        # Must create nodeuser
        self.assertTrue(
            any("adduser" in line and "nodeuser" in line for line in self.lines),
            "Containerfile must create unprivileged user 'nodeuser'",
        )
        # Must set active USER to nodeuser
        user_directives = [l for l in self.lines if l.startswith("USER ")]
        self.assertTrue(user_directives, "Containerfile must specify a USER directive")
        last_user = user_directives[-1].split()[1]
        self.assertTrue(
            last_user.startswith("nodeuser"),
            f"Active USER must be nodeuser, found: {last_user}",
        )

    def test_required_packages_installed(self):
        required_tools = ["python3", "iproute2", "iputils", "netcat-openbsd", "curl", "bash"]
        for tool in required_tools:
            self.assertIn(
                tool,
                self.content,
                f"Required diagnostic package '{tool}' is missing from Containerfile",
            )

    def test_log_directory_and_volume_defined(self):
        self.assertIn("/var/log/experiment", self.content)
        volume_lines = [l for l in self.lines if l.startswith("VOLUME ")]
        self.assertTrue(volume_lines, "Containerfile must declare a VOLUME for experiment logs")
        self.assertIn("/var/log/experiment", volume_lines[0])

    def test_prohibited_security_options_absent(self):
        for line in self.lines:
            # No published ports declared
            self.assertFalse(
                line.startswith("EXPOSE "),
                f"EXPOSE directive forbidden to maintain strict containment: {line}",
            )
            # No sudo packages or sudoers modifications
            self.assertNotIn("sudo", line.lower())
            # No SSH daemon
            self.assertNotIn("openssh", line.lower())
            self.assertNotIn("sshd", line.lower())

    def test_entrypoint_is_defined(self):
        entrypoint_lines = [l for l in self.lines if l.startswith("ENTRYPOINT ")]
        self.assertEqual(len(entrypoint_lines), 1, "Expected exactly one ENTRYPOINT")
        self.assertIn("entrypoint.sh", entrypoint_lines[0])


class EntrypointAndConfigTests(unittest.TestCase):
    def test_entrypoint_exists_and_is_executable(self):
        self.assertTrue(ENTRYPOINT.exists(), f"Missing {ENTRYPOINT}")
        file_mode = ENTRYPOINT.stat().st_mode
        self.assertTrue(
            bool(file_mode & stat.S_IXUSR),
            f"entrypoint.sh must be executable (mode: {oct(file_mode)})",
        )

    def test_entrypoint_content(self):
        content = ENTRYPOINT.read_text(encoding="utf-8")
        self.assertTrue(content.startswith("#!/bin/sh") or content.startswith("#!/bin/bash"))
        self.assertIn("LOG_DIR", content)
        self.assertIn("/app/agent/node_agent.py", content)
        self.assertIn("exec", content)

    def test_env_example_exists_and_contains_expected_keys(self):
        self.assertTrue(ENV_EXAMPLE.exists(), f"Missing {ENV_EXAMPLE}")
        content = ENV_EXAMPLE.read_text(encoding="utf-8")
        self.assertIn("NODE_NAME=", content)
        self.assertIn("LOG_DIR=", content)


if __name__ == "__main__":
    unittest.main()

