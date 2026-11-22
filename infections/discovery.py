"""Run a discovery infection written in C (or any language) as a child process.

Unlike :mod:`infections.process`, whose child only reorders a handed-in list of
linked peers, a discovery child is told the endpoints the node is *allowed* to
reach on its segment and decides for itself which ones to probe and infect. This
is the target-discovery axis -- random, local-preference, hit-list -- that a
declared-link model cannot express.

The child still never delivers anything. It talks to the node in text lines:

    node -> child (stdin)        child -> node (stdout)
    infected                     probe  <ip> <port>   (optional, a metric)
    candidate <ip> <port>  ...   infect <ip> <port>
    go            (then stdin closes)

Each ``infect <ip> <port>`` makes the *node* dial that endpoint and send the
benign infection notice; the child opens no connection to deliver it. An
endpoint that was not offered as a ``candidate`` is ignored and logged, so the
address allowlist and segment admission remain the only things that decide where
an infection can land. A crash, non-zero exit or timeout is logged and never
stops the node.
"""

import logging
import subprocess
import threading

from protocol.framing import ProtocolError

logger = logging.getLogger(__name__)


class DiscoveryInfection:
    def __init__(self, command, *, timeout=30):
        self.command = list(command)
        self.timeout = timeout

    def on_infected(self, node):
        candidates = {(host, port) for host, port in node.scan_candidates}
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
                child.stdin.write(
                    "".join(
                        [
                            "infected\n",
                            *(f"candidate {h} {p}\n" for h, p in sorted(candidates)),
                            "go\n",
                        ]
                    )
                )
                child.stdin.close()
            except OSError:
                pass  # the child exited early; its exit code is reported below
            for line in child.stdout:
                self._obey(node, candidates, line.strip())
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
    def _obey(node, candidates, line):
        words = line.split()
        if not words:
            return
        if words[0] == "probe" and len(words) == 3:
            return  # discovery metric only; the observer records real infections
        if words[0] != "infect" or len(words) != 3:
            logger.warning("infection wrote an unknown line: %.80r", line)
            return
        host, port_text = words[1], words[2]
        try:
            target = (host, int(port_text))
        except ValueError:
            logger.warning("infection named a non-integer port: %.80r", line)
            return
        if target not in candidates:
            logger.warning(
                "infection named %s:%s, which was not a candidate; ignored", host, port_text
            )
            return
        try:
            node.infect_endpoint(*target)
        except (OSError, ValueError, ProtocolError, RuntimeError) as error:
            logger.warning("could not infect %s:%s: %s", host, port_text, error)
