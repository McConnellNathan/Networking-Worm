"""Deterministic resource-failure regressions without sockets or subprocesses."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest.mock import Mock

import pytest


def test_failed_accept_thread_start_can_be_closed_and_releases_listener(monkeypatch):
    from protocol import server
    listener = Mock()
    listener.getsockname.return_value = ('127.0.0.1', 12345)
    monkeypatch.setattr(server.socket, 'socket', Mock(return_value=listener))
    thread = Mock()
    thread.start.side_effect = RuntimeError('cannot start thread')
    thread.join.side_effect = RuntimeError('cannot join thread before it is started')
    monkeypatch.setattr(server.threading, 'Thread', Mock(return_value=thread))
    instance = server.Server('b')
    with pytest.raises(RuntimeError, match='cannot start thread'):
        instance.start()
    instance.close()
    instance.close()
    assert listener.close.called


def test_close_during_handshake_does_not_publish_a_live_connection(monkeypatch):
    from protocol import client
    from protocol.messages import HelloAck
    entered, release = Event(), Event()
    sock, stream = Mock(), Mock()
    monkeypatch.setattr(client.socket, 'create_connection', Mock(return_value=sock))
    monkeypatch.setattr(client, 'DeadlineStream', Mock(return_value=stream))
    monkeypatch.setattr(client, 'write_message', Mock())

    def ack(_):
        entered.set()
        assert release.wait(2)
        return HelloAck('b')

    monkeypatch.setattr(client, 'read_message', ack)
    instance = client.Client('127.0.0.1', 6000, 'a')
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(instance.connect)
            assert entered.wait(2)
            instance.close()
            try:
                assert stream.close.called, 'close did not release the pending handshake'
            finally:
                release.set()
            with pytest.raises(ConnectionError):
                pending.result(timeout=2)
        with pytest.raises(ConnectionError):
            instance.execute_artifact('a' * 64)
        assert stream.close.called
    finally:
        release.set()
        instance.close()


def test_failed_stream_setup_closes_newly_connected_socket(monkeypatch):
    from protocol import client
    sock = Mock()
    monkeypatch.setattr(client.socket, 'create_connection', Mock(return_value=sock))
    monkeypatch.setattr(client, 'DeadlineStream', Mock(side_effect=OSError('cannot open stream')))
    instance = client.Client('127.0.0.1', 6000, 'a')
    with pytest.raises(OSError, match='cannot open stream'):
        instance.connect()
    sock.close.assert_called_once()
    instance.close()
