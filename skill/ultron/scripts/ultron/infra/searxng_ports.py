"""Select available IPv4 loopback ports for the local SearXNG service."""

import socket

DEFAULT_PORT = 8888
PORT_SCAN_SPAN = 20


class LifecycleError(RuntimeError):
    """The local service could not be safely managed."""


def _bind_port(port: int) -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        listener.bind(("127.0.0.1", int(port)))
        return listener.getsockname()[1]


def is_loopback_port_free(port: int) -> bool:
    """Check both active listeners and whether the IPv4 loopback port can be bound."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.settimeout(0.15)
            if probe.connect_ex(("127.0.0.1", port)) == 0:
                return False
        _bind_port(port)
    except OSError:
        return False
    return True


def select_loopback_port(preferred: int = DEFAULT_PORT, *, exclude: set[int] | None = None) -> int:
    """Select the preferred port, a nearby port or a port assigned by the OS."""
    excluded = exclude or set()
    nearby = range(DEFAULT_PORT, DEFAULT_PORT + PORT_SCAN_SPAN)
    for port in dict.fromkeys((preferred, *nearby)):
        if 1024 <= port <= 65535 and port not in excluded and is_loopback_port_free(port):
            return port
    try:
        port = _bind_port(0)
    except OSError as error:
        raise LifecycleError("No free loopback port could be bound for SearXNG.") from error
    if 1024 <= port <= 65535 and port not in excluded:
        return port
    raise LifecycleError("No free loopback port could be selected for SearXNG.")


def is_port_conflict_output(text: str) -> bool:
    """Recognize Docker messages for port allocation failures."""
    normalized = text.casefold()
    return any(marker in normalized for marker in (
        "port is already allocated", "address already in use", "failed programming external connectivity",
        "bind: an attempt was made to access a socket",
    ))
