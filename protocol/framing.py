"""Bounded UTF-8 JSON frames, terminated by a single newline."""

import base64
import binascii
import json
import re
from dataclasses import asdict

from .messages import (
    ArtifactAccept,
    ArtifactAck,
    ArtifactChunk,
    ArtifactCommit,
    ArtifactOffer,
    BackgroundAck,
    BackgroundMessage,
    ExecuteRequest,
    ExecuteResponse,
    Hello,
    HelloAck,
    InfectionAck,
    InfectionRequest,
    PingAck,
    PingRequest,
)

MAX_FRAME_BYTES = 64 * 1024
MAX_ERROR_CHARS = 1024
MAX_BACKGROUND_TEXT = 256
TYPES = {
    "hello": Hello,
    "hello_ack": HelloAck,
    "execute_request": ExecuteRequest,
    "execute_response": ExecuteResponse,
    "infection_request": InfectionRequest,
    "infection_ack": InfectionAck,
    "ping_request": PingRequest,
    "ping_ack": PingAck,
    "background_message": BackgroundMessage,
    "background_ack": BackgroundAck,
}
TYPES.update(
    artifact_offer=ArtifactOffer,
    artifact_accept=ArtifactAccept,
    artifact_chunk=ArtifactChunk,
    artifact_commit=ArtifactCommit,
    artifact_ack=ArtifactAck,
)


class ProtocolError(ValueError):
    """The peer supplied an invalid protocol frame."""


def validate_id(value):
    """Require a nonblank identity or correlation label."""
    if not isinstance(value, str) or not value.strip() or len(value) > 128:
        raise ProtocolError("IDs must be nonempty strings")
    return value


def valid_text(value):
    """Background text: a nonempty printable string of at most 256 characters."""
    return (
        isinstance(value, str)
        and 0 < len(value) <= MAX_BACKGROUND_TEXT
        and value.isprintable()
    )


def _decode(data):
    if not isinstance(data, dict):
        raise ProtocolError("message must be an object")
    data = data.copy()
    kind = data.pop("type", None)
    if not isinstance(kind, str) or kind not in TYPES:
        raise ProtocolError("unknown message type")
    if kind in ("hello", "hello_ack") and (
        type(data.get("version")) is not int or data["version"] != 2
    ):
        raise ProtocolError("unsupported or missing protocol version")
    try:
        message = TYPES[kind](**data)
    except TypeError as error:
        raise ProtocolError("invalid message fields") from error
    validate_id(message.node_id)
    if isinstance(message, (BackgroundMessage, BackgroundAck)):
        validate_id(message.message_id)
    elif not isinstance(message, (Hello, HelloAck)):
        validate_id(message.request_id)
    if isinstance(message, BackgroundMessage) and not valid_text(message.text):
        raise ProtocolError("invalid background text")
    if isinstance(message, (ExecuteRequest, ArtifactOffer)):
        validate_id(message.run_id)
    if isinstance(message, (ExecuteRequest, ArtifactOffer, ArtifactAck)):
        if not isinstance(message.digest, str) or not re.fullmatch(
            "[0-9a-f]{64}", message.digest
        ):
            raise ProtocolError("invalid artifact digest")
    if isinstance(message, ArtifactOffer):
        if message.kind not in ("python-pyc", "linux-elf"):
            raise ProtocolError("unsupported artifact kind")
        if type(message.size) is not int or not 0 < message.size <= 16 * 1024 * 1024:
            raise ProtocolError("invalid artifact size")
        validate_id(message.runtime)
    if isinstance(message, ArtifactChunk):
        if (
            type(message.sequence) is not int
            or message.sequence < 0
            or not isinstance(message.data, str)
        ):
            raise ProtocolError("invalid artifact chunk")
        try:
            raw = base64.b64decode(message.data, validate=True)
        except (ValueError, binascii.Error) as error:
            raise ProtocolError("invalid base64 chunk") from error
        if not 0 < len(raw) <= 32 * 1024:
            raise ProtocolError("invalid artifact chunk size")
    if isinstance(message, ExecuteResponse):
        if message.status not in ("success", "failure"):
            raise ProtocolError("invalid status")
        if message.error is not None and (
            not isinstance(message.error, str) or len(message.error) > MAX_ERROR_CHARS
        ):
            raise ProtocolError("invalid error text")
    return message


def write_message(binary_stream, message):
    """Validate and write one frame; flush so socket peers receive it immediately."""
    kind = next((name for name, cls in TYPES.items() if type(message) is cls), None)
    if kind is None:
        raise ProtocolError("unsupported message")
    data = {"type": kind, **asdict(message)}
    _decode(data)
    try:
        frame = json.dumps(data, ensure_ascii=False).encode("utf-8") + b"\n"
    except UnicodeError as error:
        raise ProtocolError("invalid Unicode") from error
    if len(frame) > MAX_FRAME_BYTES:
        raise ProtocolError("frame too large")
    remaining = memoryview(frame)
    while remaining:
        count = binary_stream.write(remaining)
        if count is None or count <= 0:
            raise OSError("incomplete frame write")
        remaining = remaining[count:]
    binary_stream.flush()


def read_message(binary_stream, max_bytes=MAX_FRAME_BYTES):
    """Read one bounded frame. Only EOF at a frame boundary returns None."""
    if not isinstance(max_bytes, int) or max_bytes <= 0:
        raise ValueError("max_bytes must be positive")
    frame = bytearray()
    while True:
        part = binary_stream.readline(max_bytes + 1 - len(frame))
        if not part:
            if not frame:
                return None
            raise ProtocolError("EOF inside frame")
        frame.extend(part)
        if len(frame) > max_bytes:
            raise ProtocolError("frame too large")
        if frame.endswith(b"\n"):
            break
    try:
        data = json.loads(frame.decode("utf-8"))
    except (ValueError, UnicodeError, RecursionError) as error:
        raise ProtocolError("invalid JSON or UTF-8") from error
    return _decode(data)
