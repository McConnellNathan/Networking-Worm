"""Run an infection written in C (or any language) as a child process.

The child never touches the network. It talks to the node in text lines:

    node -> child (stdin)        child -> node (stdout)
    infected                     infect <name>
    peer <name>   (one per linked node)
    go            (then stdin closes)

Each ``infect <name>`` line makes the node send the infection to that linked
node. A name that is not linked is ignored and logged. The binary is part of
the container image; it is never sent between nodes. A crash, a non-zero exit
or a timeout is logged and never stops the node.
"""

import logging
import subprocess
import threading
from pathlib import Path

from protocol.framing import ProtocolError

logger = logging.getLogger(__name__)
BIN_DIR = Path(__file__).resolve().parent / "bin"


def binary(name):
    """Path of a compiled infection shipped in the image."""
    return str(BIN_DIR / name)


class ProcessInfection:
    def __init__(self, command, *, timeout=30):
        self.command = list(command)
        self.timeout = timeout

    def on_infected(self, node):
        linked = node.connected_peer_ids()
        try:
            child = subprocess.Popen(
                self.command,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
            )
        except OSError as error:
            logger.warning("infection %s could not start: %s", self.command[0], error)
            return
        timed_out = threading.Event()

        def stop_child():
            timed_out.set()
            child.kill()

        timer = threading.Timer(self.timeout, stop_child)
        timer.start()
        try:
            try:
                child.stdin.write("".join(["infected\n", *(f"peer {p}\n" for p in linked), "go\n"]))
                child.stdin.close()
            except OSError:
                pass  # the child exited early; its exit code is reported below
            for line in child.stdout:
                self._obey(node, linked, line.strip())
            code = child.wait()
        finally:
            timer.cancel()
            child.kill()
            child.stdout.close()
        if timed_out.is_set():
            logger.warning("infection %s timed out after %ss", self.command[0], self.timeout)
        elif code != 0:
            logger.warning("infection %s ended with exit code %s", self.command[0], code)

    @staticmethod
    def _obey(node, linked, line):
        words = line.split()
        if len(words) != 2 or words[0] != "infect":
            if line:
                logger.warning("infection wrote an unknown line: %.80r", line)
            return
        if words[1] not in linked:
            logger.warning("infection named %r, which is not a linked node; ignored", words[1])
            return
        try:
            node.send_infection(words[1])
        except (OSError, ProtocolError) as error:
            logger.warning("could not reach %s: %s", words[1], error)
