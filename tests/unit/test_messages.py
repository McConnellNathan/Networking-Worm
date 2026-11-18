"""Record-style message contracts; imports stay inside tests during bootstrap."""

from dataclasses import FrozenInstanceError

import pytest


@pytest.mark.parametrize("kind", ["hello", "ack", "request", "response"])
def test_messages_are_immutable_records(kind):
    """Every message type must reject field reassignment like a frozen record."""
    from protocol.messages import Hello, HelloAck, ExecuteRequest, ExecuteResponse

    messages = {
        "hello": Hello(node_id="a"),
        "ack": HelloAck(node_id="b"),
        "request": ExecuteRequest("r1", "a", "a" * 64, "security-run"),
        "response": ExecuteResponse("r1", "b", "success"),
    }
    message = messages[kind]
    with pytest.raises(FrozenInstanceError):
        message.node_id = "changed"
