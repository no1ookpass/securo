"""Markers drawn on transaction rows, from whichever plugin provides them.

This sits outside `/api/plugins` on purpose: the plugins router answers 404
while plugins are off, and a list of transactions still has to render then. So
the answer is an empty list rather than a missing endpoint, and a workspace with
no annotating plugin pays one query and nothing else.

Display only. A marker may carry the category a plugin suggests; accepting it is
the ordinary bulk re-categorise, not something this route writes.
Access tokens can't reach this route (ADR 0012): no scope covers it yet.
"""

import uuid

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.database import get_async_session
from app.core.feature_flags import feature_flag
from app.core.workspace_context import WorkspaceContext, current_workspace
from app.schemas.plugin import PluginAnnotationRead
from app.services import plugin_annotation_service

router = APIRouter(prefix="/api/annotations", tags=["annotations"])


@router.get("", response_model=list[PluginAnnotationRead])
async def annotations(
    transaction_ids: list[uuid.UUID] = Query(default=[]),
    ctx: WorkspaceContext = Depends(current_workspace),
    session: AsyncSession = Depends(get_async_session),
):
    """The markers on these rows, one per row at most, in no particular order."""
    if not transaction_ids:
        return []
    if not (feature_flag("PLUGINS_ENABLED") or get_settings().debug):
        return []
    marks = await plugin_annotation_service.annotations_for(
        session, ctx.id, ctx.user_id, transaction_ids
    )
    return [
        PluginAnnotationRead(
            transaction_id=mark.transaction_id,
            label=mark.label,
            tone=mark.tone,
            tooltip=mark.tooltip,
            category_id=mark.category_id,
            category_name=mark.category_name,
        )
        for mark in marks
    ]
