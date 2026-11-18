"""Controller-injected artifact policy and connection-owned temporary storage.

This module does not verify experiment isolation or provision certificates.
Only the trusted controller may supply a context after verifying those gates.
"""

import hashlib
import importlib.util
import os
import platform
import re
import ssl
import struct
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from .framing import ProtocolError
from .validation import endpoint, identity

TRANSFER_TIMEOUT = 30
STAGING_TIMEOUT = 30
MAX_ARTIFACT_BYTES = 16 * 1024 * 1024
CHUNK_BYTES = 32 * 1024


@dataclass(frozen=True)
class RuntimeSpec:
    """Pinned runtime facts supplied independently of an incoming manifest."""

    fingerprint: str
    python_executable: str
    python_version: str
    pyc_magic: bytes
    elf_machine: int
    elf_class: int
    elf_endian: int
    elf_loader: str | None

    def __post_init__(self):
        if (
            not isinstance(self.fingerprint, str)
            or not re.fullmatch("[0-9a-f]{64}", self.fingerprint)
            or not isinstance(self.pyc_magic, bytes)
            or len(self.pyc_magic) != 4
            or not isinstance(self.python_version, str)
            or not self.python_version
            or not isinstance(self.python_executable, str)
            or not os.path.isabs(self.python_executable)
            or type(self.elf_machine) is not int
            or self.elf_machine <= 0
            or type(self.elf_class) is not int
            or self.elf_class not in (1, 2)
            or type(self.elf_endian) is not int
            or self.elf_endian not in (1, 2)
            or self.elf_loader is not None
            and (
                not isinstance(self.elf_loader, str)
                or not os.path.isabs(self.elf_loader)
                or len(self.elf_loader) > 4096
            )
        ):
            raise ValueError("invalid runtime specification")

    def verify_local(self, kind):
        """Reject a controller runtime specification incompatible with this process."""
        if not re.fullmatch("[0-9a-f]{64}", self.fingerprint):
            raise ValueError("invalid runtime fingerprint")
        if kind == "python-pyc":
            if (
                self.python_version != sys.version
                or self.pyc_magic != importlib.util.MAGIC_NUMBER
                or not os.path.isabs(self.python_executable)
                or os.path.realpath(self.python_executable)
                != os.path.realpath(sys.executable)
            ):
                raise ValueError("incompatible Python runtime")
        elif kind == "linux-elf":
            machines = {
                "x86_64": 62,
                "aarch64": 183,
                "i386": 3,
                "i686": 3,
                "armv7l": 40,
                "riscv64": 243,
            }
            if (
                sys.platform != "linux"
                or machines.get(platform.machine()) != self.elf_machine
                or self.elf_class != (2 if struct.calcsize("P") == 8 else 1)
                or self.elf_endian != (1 if sys.byteorder == "little" else 2)
            ):
                raise ValueError("incompatible ELF runtime")
        else:
            raise ValueError("unsupported artifact kind")


@dataclass(frozen=True)
class PeerIdentity:
    """Bind one configured loopback endpoint to its expected certificate ID."""

    node_id: str
    host: str
    port: int


@dataclass(frozen=True)
class TrustedRunContext:
    """Injection boundary for a verified controller, never a wire/CLI record.

    The controller owns the TLS contexts and must not mutate them after injection.
    Frozen policy collections are copied to prevent caller mutation. Providing
    this Python object is a trusted application action, not isolation evidence.
    """

    run_id: str
    node_id: str
    peers: tuple[PeerIdentity, ...]
    approved_digests: frozenset[str]
    runtime: RuntimeSpec
    client_tls: ssl.SSLContext
    server_tls: ssl.SSLContext

    def __post_init__(self):
        identity(self.run_id)
        identity(self.node_id)
        object.__setattr__(self, "peers", tuple(self.peers))
        object.__setattr__(self, "approved_digests", frozenset(self.approved_digests))
        addresses, names = set(), set()
        for peer in self.peers:
            if not isinstance(peer, PeerIdentity):
                raise ValueError("invalid peer policy")
            address = endpoint(peer.host, peer.port)
            identity(peer.node_id)
            if (
                address in addresses
                or peer.node_id in names
                or peer.node_id == self.node_id
            ):
                raise ValueError("duplicate or self peer policy")
            addresses.add(address)
            names.add(peer.node_id)
        if any(
            not isinstance(d, str) or not re.fullmatch("[0-9a-f]{64}", d)
            for d in self.approved_digests
        ):
            raise ValueError("invalid approved digest")
        self.check_tls()

    def check_tls(self):
        """Require certificate verification even if caller-owned TLS settings drift."""
        for context in (self.client_tls, self.server_tls):
            if (
                not isinstance(context, ssl.SSLContext)
                or context.verify_mode != ssl.CERT_REQUIRED
            ):
                raise ValueError("mutual TLS verification is required")
            if context.minimum_version < ssl.TLSVersion.TLSv1_2:
                raise ValueError("TLS 1.2 or newer is required")

    def expected_peer(self, address):
        """Resolve the controller's identity binding without trusting a handshake."""
        for peer in self.peers:
            if endpoint(peer.host, peer.port) == address:
                return peer.node_id
        raise PermissionError("peer endpoint not authorized")

    def authenticate(self, sock, claimed_id, expected_id=None):
        """Match the verified certificate URI SAN to the admitted node identity."""
        self.check_tls()
        if not isinstance(sock, ssl.SSLSocket) or not sock.getpeercert():
            raise PermissionError("authenticated TLS peer required")
        ids = [
            value[9:]
            for key, value in sock.getpeercert().get("subjectAltName", ())
            if key == "URI" and value.startswith("urn:node:")
        ]
        if (
            ids != [claimed_id]
            or claimed_id not in {p.node_id for p in self.peers}
            or expected_id is not None
            and claimed_id != expected_id
        ):
            raise PermissionError("certificate identity mismatch")
        return claimed_id

    def authorize(self, peer_id, run_id, digest, runtime):
        """Reject operations outside the immutable controller policy."""
        if (
            peer_id not in {p.node_id for p in self.peers}
            or run_id != self.run_id
            or digest not in self.approved_digests
            or runtime != self.runtime.fingerprint
        ):
            raise PermissionError("artifact not authorized")


def validate_artifact(path, kind, runtime):
    """Check headers and target ABI without loading bytecode or executing bytes."""
    runtime.verify_local(kind)
    with open(path, "rb") as source:
        data = source.read(MAX_ARTIFACT_BYTES + 1)
    if not 0 < len(data) <= MAX_ARTIFACT_BYTES:
        raise ValueError("invalid artifact size")
    if kind == "python-pyc":
        if (
            len(data) <= 16
            or data[:4] != runtime.pyc_magic
            or int.from_bytes(data[4:8], "little") not in (0, 1, 3)
        ):
            raise ValueError("invalid Python bytecode header")
        return
    try:
        if (
            data[:4] != b"\x7fELF"
            or data[4:7] != bytes((runtime.elf_class, runtime.elf_endian, 1))
            or data[7] not in (0, 3)
        ):
            raise ValueError("invalid ELF identification")
        endian = "<" if runtime.elf_endian == 1 else ">"
        wide = runtime.elf_class == 2
        header = struct.unpack_from(
            endian + ("HHIQQQIHHHHHH" if wide else "HHIIIIIHHHHHH"), data, 16
        )
        file_type, machine, version = header[:3]
        phoff, ehsize, phsize, phnum = header[4], header[7], header[8], header[9]
        expected_phsize = 56 if wide else 32
        if (
            file_type not in (2, 3)
            or machine != runtime.elf_machine
            or version != 1
            or ehsize != (64 if wide else 52)
            or phsize != expected_phsize
            or not 0 < phnum <= 1024
            or phoff < ehsize
            or phoff + phsize * phnum > len(data)
        ):
            raise ValueError("invalid ELF target or program headers")
        loader, executable = None, False
        for index in range(phnum):
            values = struct.unpack_from(
                endian + ("IIQQQQQQ" if wide else "IIIIIIII"),
                data,
                phoff + phsize * index,
            )
            kind_id = values[0]
            flags, offset, size = (
                (values[1], values[2], values[5])
                if wide
                else (values[6], values[1], values[4])
            )
            if offset + size > len(data):
                raise ValueError("invalid ELF segment bounds")
            executable |= kind_id == 1 and bool(flags & 1)
            if kind_id == 3:
                if loader is not None or not 1 < size <= 4096:
                    raise ValueError("invalid ELF loader")
                value = data[offset : offset + size]
                if value[-1:] != b"\0" or b"\0" in value[:-1]:
                    raise ValueError("invalid ELF loader")
                loader = value[:-1].decode("ascii")
        if not executable or loader != runtime.elf_loader:
            raise ValueError("incompatible ELF loader")
    except (IndexError, struct.error, UnicodeError) as error:
        raise ValueError("invalid ELF format") from error


class StagedArtifact:
    """Own one private, single-use artifact until execution, expiry, or abort."""

    def __init__(self, offer):
        self.offer = offer
        self._directory = tempfile.TemporaryDirectory(prefix="node-artifact-")
        self.path = Path(self._directory.name) / offer.digest
        try:
            self._file = self.path.open("xb")
        except OSError:
            self._directory.cleanup()
            raise
        self._hash = hashlib.sha256()
        self._size = 0
        self._sequence = 0
        self.expires = None

    def append(self, sequence, data):
        """Stream ordered bytes to disk without retaining a complete network payload."""
        if (
            self.expires is not None
            or sequence != self._sequence
            or not 0 < len(data) <= CHUNK_BYTES
        ):
            raise ProtocolError("invalid artifact chunk sequence")
        if self._size + len(data) > self.offer.size:
            raise ProtocolError("artifact length overrun")
        self._file.write(data)
        self._hash.update(data)
        self._size += len(data)
        self._sequence += 1

    def verify(self, runtime):
        """Commit only complete, approved bytes with a compatible file header."""
        self._file.close()
        if self._size != self.offer.size or self._hash.hexdigest() != self.offer.digest:
            raise ProtocolError("artifact length or digest mismatch")
        validate_artifact(self.path, self.offer.kind, runtime)
        self.expires = time.monotonic() + STAGING_TIMEOUT

    def recheck(self, context, peer_id, digest, run_id):
        """Recheck policy, expiry, format and on-disk bytes immediately before launch."""
        if (
            self.expires is None
            or time.monotonic() >= self.expires
            or digest != self.offer.digest
        ):
            raise ProtocolError("artifact missing, expired, or already consumed")
        context.authorize(peer_id, run_id, digest, self.offer.runtime)
        if hashlib.sha256(self.path.read_bytes()).hexdigest() != digest:
            raise ProtocolError("staged artifact changed")
        validate_artifact(self.path, self.offer.kind, context.runtime)

    def close(self):
        """Release both partial and committed bytes on every connection exit path."""
        try:
            self._file.close()
        finally:
            # A buffered flush can fail on a full filesystem. Still attempt to
            # unlink the partial file instead of relying on garbage collection.
            self._directory.cleanup()
