"""What a plugin's `annotate` call returns: one marker per row it has something
to say about.

A marker is data, never markup: a short label, a tone Securo knows how to draw,
a tooltip, and the category the plugin believes the row belongs to when it is
proposing one. The same discipline as `report_view.py`, applied to a row rather
than a page, so no marker can make the browser run or fetch anything.

The parser drops what it cannot trust rather than refusing the whole batch: one
plugin's bad row must not hide another plugin's good ones, and a marker that
names a transaction the caller never asked about is not something to draw.
"""

from __future__ import annotations

import logging
import uuid
from typing import Any, Iterable, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

logger = logging.getLogger(__name__)

#: Markers drawn from one call. A page of rows is 50-100; this is the ceiling
#: for a plugin that ignores the rows it was given.
MAX_ANNOTATIONS = 500
#: How a marker reads. Four is enough to mean something to a person, and few
#: enough that every one of them gets a colour somebody chose.
Tone = Literal["neutral", "info", "attention", "positive"]
LABEL_MAX = 40
TOOLTIP_MAX = 200


class AnnotationMark(BaseModel):
    """One row, one marker."""

    model_config = ConfigDict(extra="ignore")

    transaction_id: uuid.UUID
    label: str = Field(min_length=1, max_length=LABEL_MAX)
    tone: Tone = "neutral"
    tooltip: str | None = Field(default=None, max_length=TOOLTIP_MAX)
    category_id: uuid.UUID | None = None
    category_name: str | None = Field(default=None, max_length=100)


def parse_annotations(
    payload: Any,
    *,
    known_transactions: Iterable[uuid.UUID],
    known_categories: Iterable[uuid.UUID] = (),
) -> list[AnnotationMark]:
    """The usable markers in `payload`, in the order they came.

    `payload` is the list the plugin returned. Anything that isn't a list is
    no markers at all: a plugin that answers with a dict answered a different
    question, and guessing which list it meant is how a wrong category gets
    drawn.
    """
    if not isinstance(payload, list):
        logger.warning("An annotate call returned %s, not a list", type(payload).__name__)
        return []
    allowed_rows = set(known_transactions)
    allowed_categories = set(known_categories)
    marks: list[AnnotationMark] = []
    seen: set[uuid.UUID] = set()
    for raw in payload[:MAX_ANNOTATIONS]:
        try:
            mark = AnnotationMark.model_validate(raw)
        except ValidationError:
            logger.debug("Dropping an unusable annotation: %s", str(raw)[:200])
            continue
        if mark.transaction_id not in allowed_rows:
            logger.debug("Dropping an annotation for a row nobody asked about: %s", mark.transaction_id)
            continue
        # One marker per row: a second one would draw over the first, and which
        # survived would depend on the order the plugin happened to build them.
        if mark.transaction_id in seen:
            continue
        if mark.category_id is not None and allowed_categories and mark.category_id not in allowed_categories:
            # A category from nowhere would make the accept button write an id
            # the workspace cannot file under.
            logger.debug("Dropping an annotation naming an unknown category: %s", mark.category_id)
            mark = mark.model_copy(update={"category_id": None, "category_name": None})
        seen.add(mark.transaction_id)
        marks.append(mark)
    return marks
