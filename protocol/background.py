"""Background messages: harmless office chat a node sends to its linked nodes.

While an experiment is active, a node sends one random text from ``TEXTS`` to
one random connected linked node at once, then again after each random delay.
It uses the node's existing peer connections only, so it opens no new network
destination. A background message never changes either node's health, is
never executed, and is not written to disk by either node; the observer saves
it in the experiment's recorded history as activity.
"""

import logging
import math
import random

logger = logging.getLogger(__name__)

# Short, because a flood run can finish within a few seconds of starting.
DEFAULT_MIN_INTERVAL = 0.5
DEFAULT_MAX_INTERVAL = 2.0

TEXTS = (
    "Morning! Coffee machine is fixed.",
    "Can you send me the latest draft?",
    "Meeting moved to 2pm.",
    "Lunch at noon?",
    "Thanks, got it.",
    "Running five minutes late.",
    "Did the printer jam again?",
    "Reminder: timesheets are due Friday.",
    "Who booked the small conference room?",
    "Looks good to me.",
    "Can we push this to tomorrow?",
    "The wifi in room 3 is slow today.",
    "Happy birthday!",
    "I'll review it this afternoon.",
    "Where are the spare chargers?",
    "Out of office after 4pm.",
    "Please check the shared calendar.",
    "Great work on the presentation.",
    "Is anyone using the whiteboard?",
    "Heading home, see you tomorrow.",
)


def check_intervals(min_interval, max_interval):
    """Require finite numbers with 0 < min_interval <= max_interval; return them as floats."""
    for value in (min_interval, max_interval):
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
        ):
            raise ValueError("background message intervals must be finite numbers of seconds")
    if not 0 < min_interval <= max_interval:
        raise ValueError("background message intervals need 0 < min_interval <= max_interval")
    return float(min_interval), float(max_interval)


class BackgroundSender:
    """Send background messages until ``wait`` reports a stop.

    ``wait(seconds)`` sleeps and returns True once the node is stopping, like
    the node's stop ``threading.Event.wait``. Tests inject a fake ``wait`` and a seeded ``rng``.
    The node supplies ``connected_peer_ids()`` (its linked, connected peers)
    and ``send_background(peer_id, text)``.
    """

    def __init__(self, node, min_interval, max_interval, *, wait, rng=None):
        self.min_interval, self.max_interval = check_intervals(min_interval, max_interval)
        self.node = node
        self.wait = wait
        self.rng = rng if rng is not None else random.Random()

    def run(self):
        # Speak up at once (``wait(0)`` only reports whether the node is
        # stopping), so even a run that ends within seconds carries chatter.
        if self.wait(0):
            return
        self.send_one()
        while not self.wait(self.rng.uniform(self.min_interval, self.max_interval)):
            self.send_one()

    def send_one(self):
        """Send one message to a random connected linked peer; return it, or None."""
        peers = self.node.connected_peer_ids()
        if not peers:
            return None
        peer_id = self.rng.choice(peers)
        text = self.rng.choice(TEXTS)
        try:
            self.node.send_background(peer_id, text)
        except (OSError, ValueError) as error:  # ProtocolError is a ValueError
            logger.debug("background message to %s failed: %s", peer_id, error)
            return None
        return peer_id, text
