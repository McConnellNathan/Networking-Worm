"""Configuration validation shared by the listener, client and CLI."""

import ipaddress

from .framing import validate_id


def endpoint(host, port, *, allow_zero=False):
    """Accept literal loopback IP addresses only; never resolve external names."""
    try:
        address = ipaddress.ip_address(host)
    except ValueError as error:
        raise ValueError("host must be a literal loopback IP address") from error
    if not address.is_loopback:
        raise ValueError("only loopback addresses are supported")
    if type(port) is not int or not (0 if allow_zero else 1) <= port <= 65535:
        raise ValueError("port must be between 1 and 65535 (0 only for test listeners)")
    return str(address), port


def identity(value):
    return validate_id(value)
