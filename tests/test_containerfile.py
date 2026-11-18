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

import stat
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
CONTAINER_DIR = REPO_ROOT / "containers"
NODE_DIR = CONTAINER_DIR / "node"
CONTAINERFILE = NODE_DIR / "Containerfile"
ENTRYPOINT = NODE_DIR / "entrypoint.py"


class ContainerfileTests(unittest.TestCase):
    def setUp(self):
        self.assertTrue(CONTAINERFILE.exists(), f"Missing {CONTAINERFILE}")
        self.content = CONTAINERFILE.read_text(encoding="utf-8")
        self.lines = [line.strip() for line in self.content.splitlines()]

    def test_pinned_base_image(self):
        from_lines = [l for l in self.lines if l.startswith("FROM ")]
        self.assertEqual(len(from_lines), 2, "Expected a build stage and a runtime stage")
        for line in from_lines:
            from_image = line.split()[1]
            self.assertNotIn(":latest", from_image, "Base image must not use mutable :latest tag")
            self.assertRegex(
                from_image,
                r"^docker\.io/library/alpine:\d+\.\d+\.\d+$",
                "Base image should be a pinned release of Alpine (e.g., alpine:3.20.3)",
            )

    def runtime_stage(self):
        """The lines of the last stage: what the running container contains."""
        last_from = max(i for i, l in enumerate(self.lines) if l.startswith("FROM "))
        return self.lines[last_from:]

    def test_messaging_code_is_baked_into_the_image(self):
        runtime = " ".join(self.runtime_stage())
        for source in ("node.py", "observer.py", "experiment_names.py", "experiment_library.py", "observer_ui.html",
                       "protocol/", "infections/"):
            self.assertIn(source, runtime, f"{source} must be copied into the image")
        self.assertIn("/app/agent/", runtime)

    def test_every_copied_source_exists_in_the_repo_root_build_context(self):
        for line in self.lines:
            if not line.startswith("COPY ") or "--from=" in line:
                continue
            parts = [part for part in line.split()[1:] if not part.startswith("--")]
            for source in parts[:-1]:
                matches = list(REPO_ROOT.glob(source.rstrip("/")))
                self.assertTrue(matches, f"COPY source '{source}' is missing from the repo root")

    def test_c_infections_are_compiled_in_the_build_stage_only(self):
        last_from = max(i for i, l in enumerate(self.lines) if l.startswith("FROM "))
        build, runtime = " ".join(self.lines[:last_from]), " ".join(self.lines[last_from:])
        self.assertIn("build-base", build)
        self.assertIn("infections/", build)
        self.assertNotIn("build-base", runtime, "the running image must not contain a compiler")
        self.assertIn("--from=build", runtime)
        self.assertIn("/app/agent/infections/bin", runtime)

    def test_observer_database_directory_is_writable_by_the_unprivileged_user(self):
        chown_lines = [l for l in self.runtime_stage() if "chown" in l and "nodeuser" in l]
        self.assertTrue(any("/data" in l for l in chown_lines))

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
        self.assertIn("entrypoint.py", entrypoint_lines[0])


class EntrypointAndConfigTests(unittest.TestCase):
    def test_entrypoint_exists_and_is_executable(self):
        self.assertTrue(ENTRYPOINT.exists(), f"Missing {ENTRYPOINT}")
        file_mode = ENTRYPOINT.stat().st_mode
        self.assertTrue(
            bool(file_mode & stat.S_IXUSR),
            f"entrypoint.py must be executable (mode: {oct(file_mode)})",
        )

    def test_entrypoint_content(self):
        content = ENTRYPOINT.read_text(encoding="utf-8")
        self.assertTrue(
            content.startswith(("#!/usr/bin/env python3", "#!/bin/sh", "#!/bin/bash"))
        )
        self.assertIn("LOG_DIR", content)
        self.assertIn("/app/agent/node_agent.py", content)
        self.assertIn("exec", content)

    def test_entrypoint_environment_defaults(self):
        content = ENTRYPOINT.read_text(encoding="utf-8")
        self.assertIn("LOG_DIR", content)
        self.assertIn("/var/log/experiment", content)


if __name__ == "__main__":
    unittest.main()

