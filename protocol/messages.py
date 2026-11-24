"""Immutable wire records shared by clients and servers."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Hello:
    """Register the connecting node's identity label."""

    node_id: str
    version: int = 2


@dataclass(frozen=True)
class HelloAck:
    """Acknowledge registration and identify the listening node."""

    node_id: str
    version: int = 2


@dataclass(frozen=True)
class ExecuteRequest:
    """Request single-use execution of a verified staged digest."""

    request_id: str
    node_id: str
    digest: str
    run_id: str


@dataclass(frozen=True)
class ExecuteResponse:
    """Report an outcome without transporting the worker's output."""

    request_id: str
    node_id: str
    status: str
    error: str | None = None


@dataclass(frozen=True)
class InfectionRequest:
    request_id: str
    node_id: str
    # The service this infection targets. None means untargeted: the receiver
    # is infected regardless of what it runs (the original, link-era behaviour).
    service: str | None = None


@dataclass(frozen=True)
class InfectionAck:
    request_id: str
    node_id: str


@dataclass(frozen=True)
class PingRequest:
    """A no-op liveness check on an admitted peer connection."""

    request_id: str
    node_id: str


@dataclass(frozen=True)
class PingAck:
    request_id: str
    node_id: str


@dataclass(frozen=True)
class ArtifactOffer:
    """Describe bytes approved independently by the receiver's controller."""

    request_id: str
    node_id: str
    run_id: str
    kind: str
    size: int
    digest: str
    runtime: str


@dataclass(frozen=True)
class ArtifactAccept:
    """Accept an offer, without acknowledging verification of its bytes."""

    request_id: str
    node_id: str


@dataclass(frozen=True)
class ArtifactChunk:
    """One ordered base64 chunk within an accepted transfer."""

    request_id: str
    node_id: str
    sequence: int
    data: str


@dataclass(frozen=True)
class ArtifactCommit:
    """Finish a transfer and request byte and runtime verification."""

    request_id: str
    node_id: str


@dataclass(frozen=True)
class ArtifactAck:
    """Confirm complete verification; never grant approval to a new digest."""

    request_id: str
    node_id: str
    digest: str


@dataclass(frozen=True)
class BackgroundMessage:
    """Benign linked-peer text; never executed or used to change health.

    The receiver writes nothing to disk; only the observer saves it, as activity.
    """

    message_id: str
    node_id: str
    text: str


@dataclass(frozen=True)
class BackgroundAck:
    message_id: str
    node_id: str
