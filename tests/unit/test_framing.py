"""Wire-format checks without opening sockets."""

import io

import pytest


def test_all_message_types_round_trip_in_one_stream():
    """Preserve Unicode labels and escaped newlines while separating adjacent messages."""
    from protocol.framing import read_message, write_message
    from protocol.messages import Hello, HelloAck, ExecuteRequest, ExecuteResponse

    messages = [
        Hello("a"), HelloAck("b"),
        ExecuteRequest("r1", "a", "a" * 64, "héllo\nrun"),
        ExecuteResponse("r1", "b", "success"),
        ExecuteResponse("r2", "b", "failure", "execution failed"),
    ]
    stream = io.BytesIO()
    for message in messages:
        write_message(stream, message)
    assert stream.getvalue().count(b"\n") == len(messages)
    stream.seek(0)
    assert [read_message(stream) for _ in messages] == messages
    assert read_message(stream) is None


def test_frame_can_arrive_in_small_chunks():
    """Simulate fragmented delivery: a transport read need not contain a frame."""
    from protocol.framing import read_message
    from protocol.messages import Hello

    class Fragmented(io.BytesIO):
        """Supply at most three bytes per buffer refill without opening a socket."""

        def readinto(self, buffer):
            chunk = self.read(min(len(buffer), 3))
            buffer[:len(chunk)] = chunk
            return len(chunk)

    with io.BufferedReader(Fragmented(b'{"type":"hello","node_id":"a","version":2}\n')) as stream:
        assert read_message(stream) == Hello("a")


@pytest.mark.parametrize("payload", [
    b"not json\n",
    b'{"type":"unknown","node_id":"a"}\n',
    b'{"type":"hello","node_id":""}\n',
    b'{"type":"execute_request","request_id":"r1","node_id":"a"}\n',
    b'{"type":"execute_request","request_id":"r1","node_id":"a","code_block":42}\n',
    b'{"type":"execute_response","request_id":"r1","node_id":"b","status":"maybe"}\n',
    b"\xff\n",
    b'{"type":"hello","node_id":"a"}',
])
def test_invalid_or_truncated_frames_are_rejected(payload):
    """Malformed JSON, schema errors, invalid UTF-8, and partial EOF share one error."""
    from protocol.framing import ProtocolError, read_message

    with pytest.raises(ProtocolError):
        read_message(io.BytesIO(payload))


def test_oversized_frame_is_rejected():
    """Use a small injected limit so the size guard needs no large test payload."""
    from protocol.framing import ProtocolError, read_message

    with pytest.raises(ProtocolError):
        read_message(io.BytesIO(b"x" * 65 + b"\n"), max_bytes=64)


def test_infection_and_ping_messages_round_trip():
    from protocol.framing import read_message, write_message
    from protocol.messages import InfectionRequest, InfectionAck, PingRequest, PingAck

    records = [InfectionRequest('r1', 'a'), InfectionAck('r1', 'b'),
               PingRequest('r2', 'a'), PingAck('r2', 'b')]
    stream = io.BytesIO()
    for record in records:
        write_message(stream, record)
    stream.seek(0)
    assert [read_message(stream) for _ in records] == records
