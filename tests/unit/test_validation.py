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


def test_allowlisted_private_address_is_accepted_and_others_stay_rejected():
    from protocol.validation import allow_addresses, endpoint
    allow_addresses(['10.0.1.10', '127.0.0.1'])
    assert endpoint('10.0.1.10', 5000) == ('10.0.1.10', 5000)
    with pytest.raises(ValueError):
        endpoint('10.0.1.11', 5000)


@pytest.mark.parametrize('host', ['8.8.8.8', '192.0.2.1', 'example.com', '::',
                                  'fd00::1', '169.254.1.1', '10.0.1'])
def test_only_private_literal_addresses_can_be_allowlisted(host):
    from protocol.validation import allow_addresses, endpoint
    with pytest.raises(ValueError):
        allow_addresses([host])
    with pytest.raises(ValueError):
        endpoint(host, 5000)


def test_wildcard_bind_must_be_allowlisted_explicitly():
    from protocol.validation import allow_addresses, endpoint
    with pytest.raises(ValueError):
        endpoint('0.0.0.0', 7000)
    allow_addresses(['0.0.0.0'])
    assert endpoint('0.0.0.0', 7000) == ('0.0.0.0', 7000)
