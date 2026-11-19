"""Opt-in loopback checks: background messages travel on existing peer connections."""
import time

import pytest

pytestmark = pytest.mark.local_integration


def eventually(predicate, timeout=4):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(.02)
    raise AssertionError('condition did not become true')


class Recorder:
    def __init__(self):
        self.events = []

    def activity(self, event):
        self.events.append(event)

    def changed(self):
        pass

    def background(self):
        return [e for e in self.events if e.get('kind') == 'background']


def pair(**sender_options):
    """A receiver b and a sender a linked to it, each recording its activity."""
    from node import Node

    receiver = Node('b', port=0, allowed_node_ids=['a'])
    received = Recorder()
    receiver.server.on_activity = received.activity
    receiver.start()
    sender = Node('a', port=0, peers=[receiver.server.address], **sender_options)
    sent = Recorder()
    sender.start()
    for client in sender.clients.values():
        client.on_activity = sent.activity
    return sender, receiver, sent, received


def test_receiver_acknowledges_and_records_without_changing_health():
    sender, receiver, sent, received = pair()
    try:
        sender.send_background('b', 'Lunch at noon?')
        assert receiver.health == 'healthy' and sender.health == 'healthy'
        [event] = eventually(received.background)
        assert event['event'] == 'received' and event['peer_id'] == 'a'
        assert event['text'] == 'Lunch at noon?'
        [out] = sent.background()
        assert out['event'] == 'sent' and out['peer_id'] == 'b' and out['text'] == 'Lunch at noon?'
        assert out['request_id'] == event['request_id']
    finally:
        sender.close()
        receiver.close()


def test_node_sends_background_messages_once_the_run_starts_and_stops_on_stop():
    sender, receiver, _, received = pair(background_interval=(.02, .05))
    try:
        time.sleep(.2)
        assert received.background() == [], 'nothing is sent before the run starts'
        sender.on_run_started()
        eventually(lambda: len(received.background()) >= 3)
        assert receiver.health == 'healthy'
        sender.request_stop()
        time.sleep(.15)
        count = len(received.background())
        time.sleep(.2)
        assert len(received.background()) == count
    finally:
        sender.close()
        receiver.close()


def test_disabled_background_messages_send_nothing():
    sender, receiver, _, received = pair(background_interval=None)
    try:
        sender.on_run_started()
        time.sleep(.3)
        assert received.background() == []
    finally:
        sender.close()
        receiver.close()
