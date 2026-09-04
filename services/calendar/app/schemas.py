"""Pydantic request models."""
from __future__ import annotations

from typing import Optional

from pydantic import BaseModel, Field

_HEX_COLOR = r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$"


class EventCreate(BaseModel):
    summary: str = Field(min_length=1, max_length=500)
    dtstart: str  # ISO 8601 date or datetime (optionally with offset / Z)
    dtend: Optional[str] = None
    all_day: bool = False
    description: str = ""
    location: str = ""
    calendar_href: Optional[str] = None  # calendar id
    rrule: Optional[str] = None
    color: Optional[str] = None


class EventUpdate(BaseModel):
    summary: Optional[str] = Field(default=None, min_length=1, max_length=500)
    dtstart: Optional[str] = None
    dtend: Optional[str] = None
    all_day: Optional[bool] = None
    description: Optional[str] = None
    location: Optional[str] = None
    calendar_href: Optional[str] = None
    rrule: Optional[str] = None
    color: Optional[str] = None


class CalendarCreate(BaseModel):
    name: str = Field(default="New calendar", min_length=1, max_length=120)
    color: str = Field(default="#5b8abf", pattern=_HEX_COLOR)


class CalendarUpdate(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=120)
    color: Optional[str] = Field(default=None, pattern=_HEX_COLOR)


class SubscriptionCreate(BaseModel):
    """Subscribe to a remote ICS feed. The name defaults to the feed's own."""

    url: str = Field(min_length=1, max_length=2000)
    name: Optional[str] = Field(default=None, min_length=1, max_length=120)
    color: Optional[str] = Field(default=None, pattern=_HEX_COLOR)
