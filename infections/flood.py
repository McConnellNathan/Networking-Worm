"""Flood: an infected node sends the infection once to every linked node."""

import logging

from protocol.framing import ProtocolError

logger = logging.getLogger(__name__)


class Flood:
    def on_infected(self, node):
        for peer_id in node.connected_peer_ids():
            try:
                node.send_infection(peer_id)
            except (OSError, ProtocolError) as error:
                logger.warning("flood: could not reach %s: %s", peer_id, error)
