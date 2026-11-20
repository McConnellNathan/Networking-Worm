"""Background messages: benign linked-peer text that never changes health."""
import io
import random

import pytest


def round_trip(message):
    from protocol.framing import read_message, write_message

    stream = io.BytesIO()
    write_message(stream, message)
    stream.seek(0)
    return read_message(stream)


def test_background_message_and_ack_round_trip():
    from protocol.messages import BackgroundAck, BackgroundMessage

    message = BackgroundMessage('m1', 'a', 'Lunch at noon?')
    ack = BackgroundAck('m1', 'b')
    assert round_trip(message) == message
    assert round_trip(ack) == ack


@pytest.mark.parametrize('text', ['', 'x' * 257, 'line\nbreak', 'bell\x07', 42, None])
def test_oversized_empty_or_non_printable_text_is_rejected_on_the_wire(text):
    from protocol.framing import ProtocolError, write_message
    from protocol.messages import BackgroundMessage

    with pytest.raises(ProtocolError):
        write_message(io.BytesIO(), BackgroundMessage('m1', 'a', text))


def test_observer_metadata_accepts_background_text_within_bounds():
    from protocol.activity import observer_metadata

    event = {'event': 'received', 'kind': 'background', 'peer_id': 'a',
             'request_id': 'm1', 'text': 'x' * 256}
    assert observer_metadata(event) == event


@pytest.mark.parametrize('text', ['x' * 257, 'tab\tchar', '', 7])
def test_observer_metadata_rejects_oversized_or_non_printable_text(text):
    from protocol.activity import observer_metadata

    with pytest.raises(ValueError):
        observer_metadata({'event': 'sent', 'kind': 'background', 'text': text})


class FakeNode:
    """Only what the sender may use: connected linked peers and the send call."""

    def __init__(self, linked, failing=()):
        self.linked, self.failing = list(linked), set(failing)
        self.sent = []

    def connected_peer_ids(self):
        return list(self.linked)

    def send_background(self, peer_id, text):
        if peer_id in self.failing:
            raise ConnectionError('peer went away')
        self.sent.append((peer_id, text))


class FakeWait:
    """A fake clock: records each requested delay and reports stop after ``rounds``."""

    def __init__(self, rounds):
        self.rounds, self.delays = rounds, []

    def __call__(self, seconds):
        self.delays.append(seconds)
        return len(self.delays) > self.rounds


def test_sender_waits_within_interval_and_sends_only_to_connected_linked_peers():
    """Linked-only end to end is checked by the loopback experiment test."""
    from protocol.background import TEXTS, BackgroundSender

    node = FakeNode(['b', 'c'])
    wait = FakeWait(rounds=50)
    BackgroundSender(node, 2, 8, rng=random.Random(7), wait=wait).run()

    assert len(node.sent) == 50  # one at once (the wait(0) round), then one per interval
    assert {peer for peer, _ in node.sent} == {'b', 'c'}
    assert all(text in TEXTS for _, text in node.sent)
    assert wait.delays[0] == 0
    assert all(2 <= delay <= 8 for delay in wait.delays[1:])


def test_sender_stops_on_stop_without_sending_again():
    from protocol.background import BackgroundSender

    node = FakeNode(['b'])
    wait = FakeWait(rounds=0)
    BackgroundSender(node, 1, 1, rng=random.Random(1), wait=wait).run()
    assert node.sent == [] and wait.delays == [0]


def test_sender_speaks_before_the_first_interval_so_short_runs_carry_traffic():
    from protocol.background import BackgroundSender

    node = FakeNode(['b'])
    wait = FakeWait(rounds=1)  # the run ends during the first interval wait
    BackgroundSender(node, 5, 8, rng=random.Random(1), wait=wait).run()
    assert len(node.sent) == 1 and len(wait.delays) == 2


def test_default_interval_is_short_enough_for_a_few_second_run():
    from protocol.background import DEFAULT_MAX_INTERVAL, DEFAULT_MIN_INTERVAL

    assert 0 < DEFAULT_MIN_INTERVAL <= DEFAULT_MAX_INTERVAL <= 2.0


def test_sender_survives_a_lost_peer_and_skips_rounds_with_no_peers():
    from protocol.background import BackgroundSender

    node = FakeNode([], failing={'b'})
    wait = FakeWait(rounds=2)
    BackgroundSender(node, 1, 2, rng=random.Random(3), wait=wait).run()
    assert node.sent == []
    node.linked = ['b', 'c']
    BackgroundSender(node, 1, 2, rng=random.Random(3), wait=FakeWait(rounds=20)).run()
    assert node.sent and {peer for peer, _ in node.sent} == {'c'}


def test_shipped_texts_are_valid_wire_text():
    from protocol.background import TEXTS
    from protocol.framing import valid_text

    assert len(TEXTS) >= 20 and len(set(TEXTS)) == len(TEXTS)
    assert all(valid_text(text) for text in TEXTS)


@pytest.mark.parametrize('bounds', [(0, 1), (-1, 2), (3, 2), (True, 2), ('1', 2),
                                    (1, float('inf')), (float('nan'), 2)])
def test_sender_rejects_invalid_intervals(bounds):
    from protocol.background import BackgroundSender

    with pytest.raises(ValueError):
        BackgroundSender(FakeNode([]), *bounds, wait=FakeWait(0))
