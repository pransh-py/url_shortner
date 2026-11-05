"""The narrow database view shared with public resolution and cache serialization."""

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID


@dataclass(frozen=True)
class ResolvedLink:
    link_id: UUID
    code: str
    target_url: str | None
    state: str
    expires_at: datetime | None
    version: int
