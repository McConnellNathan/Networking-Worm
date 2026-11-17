"""Configuration validation shared by the listener, client and CLI."""

import ipaddress

from .framing import validate_id

# Private IPv4 ranges a topology may use. Nothing outside them can be allowlisted.
_PRIVATE_NETWORKS = tuple(
    ipaddress.ip_network(block)
    for block in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
)
_WILDCARD = ipaddress.ip_address("0.0.0.0")

# Addresses this process was started with. Empty means loopback only.
_allowed = set()


def allow_addresses(hosts):
    """Permit the topology addresses this process was started with.

    Only literal private IPv4 addresses are accepted, plus ``0.0.0.0`` so the
    observer can listen on all of its internal networks. Loopback is always
    permitted and is ignored here. Names are never resolved.
    """
    accepted = set()
    for host in hosts:
        try:
            address = ipaddress.ip_address(host)
        except ValueError as error:
            raise ValueError("host must be a literal IP address") from error
        if address.is_loopback:
            continue
        if address != _WILDCARD and not (
            address.version == 4
            and any(address in network for network in _PRIVATE_NETWORKS)
        ):
            raise ValueError(f"{host} is not a private topology address")
        accepted.add(address)
    _allowed.update(accepted)


def endpoint(host, port, *, allow_zero=False):
    """Accept loopback or allowlisted literal IP addresses; never resolve names."""
    try:
        address = ipaddress.ip_address(host)
    except ValueError as error:
        raise ValueError("host must be a literal IP address") from error
    if not address.is_loopback and address not in _allowed:
        raise ValueError("only loopback and allowlisted topology addresses are supported")
    if type(port) is not int or not (0 if allow_zero else 1) <= port <= 65535:
        raise ValueError("port must be between 1 and 65535 (0 only for test listeners)")
    return str(address), port


def identity(value):
    return validate_id(value)
