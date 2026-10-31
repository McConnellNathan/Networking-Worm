"""Opt-in regressions for invalid connections and admission before handshakes."""

from concurrent.futures import ThreadPoolExecutor
import json
import socket
from threading import Event
import time

import pytest


pytestmark = pytest.mark.local_integration


@pytest.mark.parametrize("fault", ["timeout", "malformed", "mismatch", "truncated", "eof"])
def test_invalid_connection_requires_explicit_reconnect(fault):
    """A late or invalid reply must not leak into a later submission.

    A small scripted TCP peer supplies faults the production server should never
    emit. No submitted code is executed, and no private client state is inspected.
    """
    from protocol.client import Client
    from protocol.framing import ProtocolError

    release_late_reply = Event()
    closed = Event()

    def reply(stream, message):
        stream.write(json.dumps(message).encode() + b"\n")
        stream.flush()

    def serve(listener):
        sources = []
        for session in range(2):
            connection, _ = listener.accept()
            with connection:
                connection.settimeout(3)
                with connection.makefile("rwb") as stream:
                    hello = json.loads(stream.readline())
                    assert hello == {"type": "hello", "node_id": "a"}
                    reply(stream, {"type": "hello_ack", "node_id": "b"})
                    request = json.loads(stream.readline())
                    assert request["type"] == "execute_request"
                    assert request["node_id"] == "a"
                    sources.append(request["code_block"])
                    response = {
                        "type": "execute_response", "node_id": "b",
                        "request_id": request["request_id"],
                        "status": "success", "error": None,
                    }
                    if session == 1:
                        reply(stream, response)
                        continue
                    if fault == "timeout":
                        assert release_late_reply.wait(3)
                        try:
                            reply(stream, response)
                        except (BrokenPipeError, ConnectionResetError):
                            pass  # A closed client may reject the deliberately late reply.
                    elif fault == "malformed":
                        stream.write(b"not json\n")
                        stream.flush()
                    elif fault == "mismatch":
                        reply(stream, {**response, "request_id": "wrong-request"})
                    else:
                        if fault == "truncated":
                            stream.write(b'{"type":"execute_response"')
                            stream.flush()
                        connection.shutdown(socket.SHUT_WR)
                    # A second request on this stream would prove unsafe reuse/retry.
                    try:
                        assert stream.readline() == b""
                    except ConnectionResetError:
                        pass
                    closed.set()
        return sources

    with socket.socket() as listener, ThreadPoolExecutor(max_workers=1) as pool:
        listener.bind(("127.0.0.1", 0))
        listener.listen(2)
        listener.settimeout(3)
        client = Client(*listener.getsockname(), node_id="a", timeout=0.5)
        peer = pool.submit(serve, listener)
        try:
            client.connect()
            with pytest.raises((OSError, ProtocolError)):
                client.send_code("print('initial')")
            with pytest.raises(ConnectionError):
                client.send_code("print('must not be sent')")
            release_late_reply.set()
            assert closed.wait(3), "client did not close its invalid connection"
            client.connect()
            assert client.send_code("print('fresh')").status == "success"
            assert peer.result(timeout=3) == ["print('initial')", "print('fresh')"]
        finally:
            release_late_reply.set()
            client.close()
            # Propagate assertions from the peer and bound thread cleanup on failure.
            peer.result(timeout=4)


def test_pending_handshake_consumes_capacity_and_disconnect_releases_it():
    """An unregistered connection reserves the only slot without running any code."""
    from protocol.framing import read_message, write_message
    from protocol.messages import Hello, HelloAck
    from protocol.server import Server

    server = Server(
        node_id="b", host="127.0.0.1", port=0, allowed_node_ids={"a"},
        max_clients=1, handshake_timeout=5,
    )
    try:
        server.start()
        with socket.create_connection(server.address, timeout=1) as pending:
            # Leave the first connection open without sending its Hello.
            with socket.create_connection(server.address, timeout=1) as excess:
                try:
                    assert excess.recv(1) == b"", "excess connection was not closed"
                except ConnectionResetError:
                    pass

        # Handler cleanup is asynchronous; retry admission, never execution requests.
        deadline = time.monotonic() + 3
        while True:
            try:
                with socket.create_connection(server.address, timeout=1) as sock:
                    with sock.makefile("rwb") as stream:
                        write_message(stream, Hello("a"))
                        stream.flush()
                        accepted = read_message(stream)
                if accepted is not None:
                    assert accepted == HelloAck("b")
                    break
            except (ConnectionResetError, BrokenPipeError):
                pass
            assert time.monotonic() < deadline, "pending handshake leaked capacity"
            time.sleep(0.01)
    finally:
        server.close()


@pytest.mark.parametrize('owner', ['client', 'node'])
def test_close_interrupts_handshake_without_waiting_for_acknowledgement(owner):
    """Cleanup must wake a blocked handshake well before its 30-second deadline."""
    from node import Node
    from protocol.client import Client
    from protocol.framing import read_message
    from protocol.messages import Hello

    handshake_received = Event()

    def serve(listener):
        connection, _ = listener.accept()
        with connection:
            connection.settimeout(3)
            with connection.makefile('rwb') as stream:
                assert read_message(stream) == Hello('a')
                handshake_received.set()
                # Withhold HelloAck: only client-side cleanup should end this read.
                return stream.read(1)

    with socket.socket() as listener, ThreadPoolExecutor(max_workers=2) as pool:
        listener.bind(('127.0.0.1', 0))
        listener.listen(1)
        listener.settimeout(3)
        address = listener.getsockname()
        if owner == 'client':
            instance = Client(*address, node_id='a', timeout=30)
            start = instance.connect
        else:
            instance = Node('a', port=0, peers=[address], client_timeout=30)
            start = instance.start
        peer = pool.submit(serve, listener)
        startup = pool.submit(start)
        try:
            assert handshake_received.wait(2)
            instance.close()
            if owner == 'client':
                with pytest.raises(ConnectionError):
                    startup.result(timeout=1)
            else:
                startup.result(timeout=1)
                assert instance.clients == {}
            assert peer.result(timeout=1) == b''
        finally:
            instance.close()
