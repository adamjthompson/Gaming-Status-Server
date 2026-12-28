"""Reading JSON that came from somewhere else."""

from __future__ import annotations

import json
from typing import Any


def load_json(data: str | bytes) -> Any:
    """json.loads, raising ValueError for anything that can't be read. JSON
    nested thousands of levels deep raises RecursionError instead, which
    callers that expect bad JSON would let through."""
    try:
        return json.loads(data)
    except RecursionError:
        raise ValueError("the JSON is nested too deeply") from None
