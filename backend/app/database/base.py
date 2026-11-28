"""Shared SQLAlchemy declarative base for NexaCRM AI."""

from __future__ import annotations

from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    """Single metadata registry used by all ORM and view mappings."""
