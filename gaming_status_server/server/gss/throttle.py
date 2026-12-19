"""Per-device limits on how fast messages are relayed.

A device that sends faster than this is slowed down, not cut off: the
Server waits before relaying its next message, and the WebSocket's own flow
control holds the device back. The Agent's Ubisoft icons come in bursts of
thousands of small messages; the burst allowances let those through at full
speed, and a runaway device can't flood the broker.
"""

from __future__ import annotations

MESSAGES_PER_SECOND = 20
MESSAGE_BURST = 500
BYTES_PER_SECOND = 512 * 1024
BYTE_BURST = 16 * 1024 * 1024


class Throttle:
    def __init__(self, now: float, messages_per_second: float = MESSAGES_PER_SECOND,
                 message_burst: float = MESSAGE_BURST, bytes_per_second: float = BYTES_PER_SECOND,
                 byte_burst: float = BYTE_BURST):
        self._rates = (messages_per_second, bytes_per_second)
        self._bursts = (message_burst, byte_burst)
        self._tokens = [message_burst, byte_burst]
        self._last = now

    def delay(self, size: int, now: float) -> float:
        """Take one message of size bytes; return how many seconds to wait first."""
        elapsed = max(0.0, now - self._last)
        self._last = now
        wait = 0.0
        for i, cost in enumerate((1, size)):
            self._tokens[i] = min(self._bursts[i], self._tokens[i] + elapsed * self._rates[i]) - cost
            if self._tokens[i] < 0:
                wait = max(wait, -self._tokens[i] / self._rates[i])
        return wait
