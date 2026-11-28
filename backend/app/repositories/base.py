"""Shared plumbing for the repository layer."""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession


def page_to_offset(page: int, page_size: int) -> int:
    """Convert a 1-based page number into a zero-based row offset."""
    return (page - 1) * page_size


class BaseRepository:
    """Minimal base class holding the request-scoped database session.

    Repositories are constructed per request by the API layer, receive the
    request-scoped session, and never own session lifecycle.
    """

    def __init__(self, session: AsyncSession) -> None:
        self.session = session
