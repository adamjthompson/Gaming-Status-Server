"""Limits on failed pairing attempts.

Each address gets a few wrong codes per window, and all addresses together
get a fixed number, so guessing a code stays impractical even from many
addresses. Successful pairings don't count.
"""

from __future__ import annotations

from collections import deque


class FailureLimiter:
    def __init__(self, per_address: int = 10, overall: int = 100, window: float = 15 * 60):
        self.per_address = per_address
        self.overall = overall
        self.window = window
        self._by_address: dict[str, deque[float]] = {}
        self._all: deque[float] = deque()

    def retry_after(self, address: str, now: float) -> int:
        """Seconds until this address may try again; 0 if it may now."""
        self._prune(now)
        waits = []
        mine = self._by_address.get(address)
        if mine and len(mine) >= self.per_address:
            waits.append(mine[0] + self.window - now)
        if len(self._all) >= self.overall:
            waits.append(self._all[0] + self.window - now)
        return max(1, int(max(waits)) + 1) if waits else 0

    def record_failure(self, address: str, now: float) -> None:
        self._by_address.setdefault(address, deque()).append(now)
        self._all.append(now)

    def _prune(self, now: float) -> None:
        cutoff = now - self.window
        while self._all and self._all[0] <= cutoff:
            self._all.popleft()
        for address in list(self._by_address):
            times = self._by_address[address]
            while times and times[0] <= cutoff:
                times.popleft()
            if not times:
                del self._by_address[address]
