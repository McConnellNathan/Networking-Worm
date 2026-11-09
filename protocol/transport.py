"""Socket streams with absolute per-frame deadlines (including slow senders)."""

import socket
import time


class DeadlineStream:
    def __init__(self, sock, timeout):
        self.sock = sock
        self.stream = sock.makefile("rwb")
        self.reset(timeout)

    def reset(self, timeout):
        self.deadline = time.monotonic() + timeout

    def _remaining(self):
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("frame deadline exceeded")
        self.sock.settimeout(remaining)

    def readline(self, limit):
        result = bytearray()
        while len(result) < limit:
            self._remaining()
            part = self.stream.read(1)
            if not part:
                break
            result.extend(part)
            if part == b"\n":
                break
        return bytes(result)

    def write(self, data):
        self._remaining()
        return self.stream.write(data)

    def flush(self):
        self._remaining()
        self.stream.flush()

    def close(self):
        # Shutdown before closing the file so buffered data is never sent again.
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            self.stream.close()
        except OSError:
            pass
        finally:
            self.sock.close()
