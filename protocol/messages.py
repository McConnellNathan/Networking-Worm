"""Immutable wire records shared by clients and servers."""
from dataclasses import dataclass


@dataclass(frozen=True)
class Hello:
    """Register the connecting node's identity label."""
    node_id: str


@dataclass(frozen=True)
class HelloAck:
    """Acknowledge registration and identify the listening node."""
    node_id: str


@dataclass(frozen=True)
class ExecuteRequest:
    """Submit literal Python source under a unique correlation ID."""
    request_id: str
    node_id: str
    code_block: str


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
