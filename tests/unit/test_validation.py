"""Configuration fails closed before opening sockets."""
import pytest


@pytest.mark.parametrize('host', ['0.0.0.0', '192.0.2.1', 'example.com', '::'])
def test_non_loopback_endpoints_are_rejected(host):
    from protocol.client import Client
    from protocol.server import Server
    with pytest.raises(ValueError):
        Client(host, 6000, 'a')
    with pytest.raises(ValueError):
        Server('b', host=host)


@pytest.mark.parametrize('timeout', [0, -1, float('inf'), float('nan'), True])
def test_invalid_deadlines_are_rejected(timeout):
    from protocol.client import Client
    from protocol.server import Server
    with pytest.raises(ValueError):
        Client('127.0.0.1', 6000, 'a', timeout=timeout)
    with pytest.raises(ValueError):
        Server('b', handshake_timeout=timeout)
