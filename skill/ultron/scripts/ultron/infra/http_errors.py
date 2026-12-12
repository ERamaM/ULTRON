"""HTTP client exceptions shared by the safe client and the vendor request budget."""

from __future__ import annotations


class RequestBudgetExceeded(RuntimeError):
    """Raised when the global or per-host request budget is spent.

    ``scope`` is ``"global"``, ``"host"`` (then ``host`` names the host) or ``"vendor"`` (then ``vendor`` names
    the ATS vendor whose run budget is spent and ``host`` the tenant host that was about to be called).
    ``timed_out`` reports a deadline, including a wait that no longer fits. ``reserved`` means
    another stage still has an allowance. Neither changes the underlying request cap.
    """

    def __init__(self, message: str = "", *, scope: str = "global", host: str = "", vendor: str = "",
                 timed_out: bool = False, reserved: bool = False) -> None:
        super().__init__(message)
        self.scope = scope
        self.timed_out = timed_out
        self.reserved = reserved
        self.host = host
        self.vendor = vendor


class HttpError(RuntimeError):
    """Raised when an HTTP request fails transport, TLS, status, or size checks."""

    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class HostBlocked(HttpError):
    """The host is quarantined by the active request policy."""

    def __init__(self, host: str, message: str = "") -> None:
        super().__init__(message or f"host_blocked: {host}")
        self.host = host


class SourceChallenge(HostBlocked):
    """An HTTP 200 response contained a confirmed browser challenge."""


class VendorBlocked(HostBlocked):
    """Hosts of this ATS vendor answered 403/429 too often in this run; no host of the vendor is called again.

    ``host`` is the host that was about to be called; ``vendor`` names the blocked vendor."""

    def __init__(self, vendor: str, host: str) -> None:
        super().__init__(host, f"vendor_blocked: {vendor}")
        self.vendor = vendor
