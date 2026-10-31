"""Explicit infection is a peer protocol event, never an execution side effect."""
import io


def test_infection_messages_round_trip():
    from protocol.framing import read_message, write_message
    from protocol.messages import InfectionRequest, InfectionAck

    stream = io.BytesIO()
    request = InfectionRequest('r1', 'sender')
    ack = InfectionAck('r1', 'receiver')
    write_message(stream, request)
    write_message(stream, ack)
    stream.seek(0)
    assert read_message(stream) == request
    assert read_message(stream) == ack


def test_node_infection_is_idempotent_and_notifies_observer():
    from unittest.mock import Mock
    import node

    instance = node.Node('receiver', port=0)
    reporter = Mock()
    instance._reporter = reporter
    try:
        assert instance.health == 'healthy'
        instance._infect('sender')
        instance._infect('sender')
        assert instance.health == 'infected'
        reporter.changed.assert_called_once()
    finally:
        instance._reporter = None
        instance.close()
