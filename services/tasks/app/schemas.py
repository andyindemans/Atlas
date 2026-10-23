"""Pydantic request models.

Update models distinguish "field omitted" from "field set to null" through
``model_fields_set``, so clearing an assignee or a due date is expressible.
"""
from __future__ import annotations

from datetime import date
from typing import Literal, Optional

from pydantic import BaseModel, Field

_HEX_COLOR = r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$"
_HHMM = r"^(?:[01]\d|2[0-3]):[0-5]\d$"

IntervalUnit = Literal["day", "week", "month"]
Slot = Literal["morning", "evening", "anytime"]


class PersonCreate(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    color: str = Field(default="#5b8abf", pattern=_HEX_COLOR)


class PersonUpdate(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=60)
    color: Optional[str] = Field(default=None, pattern=_HEX_COLOR)


class TaskCreate(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    notes: str = Field(default="", max_length=5000)
    assignee_id: Optional[str] = None
    interval_value: Optional[int] = Field(default=None, ge=1, le=999)
    interval_unit: Optional[IntervalUnit] = None
    due_date: Optional[date] = None
    due_time: Optional[str] = Field(default=None, pattern=_HHMM)


class TaskUpdate(BaseModel):
    title: Optional[str] = Field(default=None, min_length=1, max_length=300)
    notes: Optional[str] = Field(default=None, max_length=5000)
    assignee_id: Optional[str] = None
    interval_value: Optional[int] = Field(default=None, ge=1, le=999)
    interval_unit: Optional[IntervalUnit] = None
    due_date: Optional[date] = None
    due_time: Optional[str] = Field(default=None, pattern=_HHMM)


class DoneRequest(BaseModel):
    by: Optional[str] = None  # person id credited; defaults to the assignee


class StepIn(BaseModel):
    """A routine step as sent by the client.

    ``id`` names an existing step of the same routine so a retitled step keeps
    its row (and today's tick). Omit it for a new step. A bare string is also
    accepted where a step is expected and means "match by title".
    """

    id: Optional[str] = None
    title: str = Field(min_length=1, max_length=300)


StepsIn = list[StepIn | str]


class RoutineCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    slot: Slot = "morning"
    assignee_id: Optional[str] = None
    steps: StepsIn = Field(default_factory=list, max_length=100)


class RoutineUpdate(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=120)
    slot: Optional[Slot] = None
    assignee_id: Optional[str] = None
    steps: Optional[StepsIn] = Field(default=None, max_length=100)


class CheckRequest(BaseModel):
    checked: bool = True
    by: Optional[str] = None
