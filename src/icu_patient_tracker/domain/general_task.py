"""Housekeeping reminders that belong to the unit rather than to one patient."""

from __future__ import annotations

from uuid import UUID

# Housekeeping is a personal hand-off list (for example "tell night shift about
# the dog in bed 4 that isn't on the census"), so it is stored apart from every
# patient. Board rows and digest entries still carry Task objects; this fixed
# identity stands in for the patient and hospital day those surfaces expect.
GENERAL_ID = UUID(int=0)
GENERAL_LABEL = "General"


def is_general(identifier: UUID | None) -> bool:
    """Return whether a board or digest identity refers to the General pile."""
    return identifier == GENERAL_ID
