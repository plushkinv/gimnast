"""Transport-independent values for bounded application repository queries."""

from dataclasses import dataclass
from typing import Any, Literal


@dataclass(frozen=True)
class Where:
    field: str
    operator: Literal["eq", "ne", "lt", "lte", "gt", "gte", "in", "is_null"]
    value: Any = None


@dataclass(frozen=True)
class Sort:
    field: str
    descending: bool = False
