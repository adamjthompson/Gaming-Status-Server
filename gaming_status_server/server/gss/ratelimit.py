"""Limits for requests that aren't authenticated yet.

FailureLimiter: each address gets a few wrong codes (or passwords) per
window. Once all addresses together reach a fixed number, each gets only one,
so guessing stays impractical even from many addresses, and nobody else's
wrong codes can lock out someone with a right one. Right codes don't count.

PendingLimiter: how many pairing requests and not-yet-identified device
connections may be open at once, per address and overall, so slow or idle
connections can't tie the Server up.
"""

from __future__ import annotations

import ipaddress
from collections import deque

from aiohttp import web

PENDING_PER_ADDRESS = 8
PENDING_OVERALL = 64
BUSY_RETRY_AFTER = 10


def bucket(address: str) -> str:
    """What limits count by: the address, or for a public IPv6 address its
    /64, which one home is usually given whole (so it can't count as
    billions of addresses)."""
    try:
        addr = ipaddress.ip_address(address)
    except ValueError:
        return address
    if addr.version == 6 and addr.is_global:
        return str(ipaddress.ip_network(f"{addr}/64", strict=False))
    return address


def busy_response() -> web.Response:
    return web.json_response(
        {"error": "busy", "message": "The Server is busy. Try again shortly."},
        status=503,
        headers={"Retry-After": str(BUSY_RETRY_AFTER)},
    )


class PendingLimiter:
    def __init__(self, per_address: int = PENDING_PER_ADDRESS, overall: int = PENDING_OVERALL):
        self.per_address = per_address
        self.overall = overall
        self._by_address: dict[str, int] = {}
        self._total = 0

    def acquire(self, address: str) -> bool:
        """Take a slot; False if the address or the Server has none free."""
        address = bucket(address)
        if self._total >= self.overall or self._by_address.get(address, 0) >= self.per_address:
            return False
        self._by_address[address] = self._by_address.get(address, 0) + 1
        self._total += 1
        return True

    def release(self, address: str) -> None:
        address = bucket(address)
        count = self._by_address.get(address, 0)
        if count <= 1:
            self._by_address.pop(address, None)
        else:
            self._by_address[address] = count - 1
        self._total = max(0, self._total - 1)

    @property
    def total(self) -> int:
        return self._total


class FailureLimiter:
    def __init__(self, per_address: int = 10, overall: int = 500, window: float = 15 * 60):
        self.per_address = per_address
        self.overall = overall
        self.window = window
        self._by_address: dict[str, deque[float]] = {}
        self._all: deque[tuple[float, str]] = deque()

    def retry_after(self, address: str, now: float) -> int:
        """Seconds until this address may try again; 0 if it may now.

        Past the overall limit, an address with no wrong codes may still try
        once, so other people's wrong codes can't lock out someone with a
        right one."""
        self._prune(now)
        mine = self._by_address.get(bucket(address))
        if not mine:
            return 0
        waits = []
        if len(mine) >= self.per_address:
            waits.append(mine[0] + self.window - now)
        if len(self._all) >= self.overall:
            waits.append(self._all[0][0] + self.window - now)
        return max(1, int(max(waits)) + 1) if waits else 0

    def record_failure(self, address: str, now: float) -> None:
        address = bucket(address)
        self._by_address.setdefault(address, deque()).append(now)
        self._all.append((now, address))

    def _prune(self, now: float) -> None:
        cutoff = now - self.window
        while self._all and self._all[0][0] <= cutoff:
            _, address = self._all.popleft()
            times = self._by_address[address]
            times.popleft()
            if not times:
                del self._by_address[address]
