"""Markers a plugin draws on transaction rows.

The shapes are the ones reconciliation questions already use in the list, so a
workspace with a plugin installed gains a chip beside the ones it had, drawn by
the same kind of component and fed the same way: one call for the rows on
screen, not one per row.

A plugin is handed the rows in one batch, so a page costs one call into the
runner rather than fifty. Nothing here writes: a marker can carry a category
the plugin suggests, and accepting that is the ordinary transactions API.
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.app_clock import app_today
from app.core.config import get_settings
from app.models.category import Category
from app.models.transaction import Transaction
from app.models.user import User
from app.models.workspace_plugin import WorkspacePlugin
from app.plugins.annotation_view import AnnotationMark, parse_annotations
from app.plugins.manifest import Manifest, parse_manifest

logger = logging.getLogger(__name__)

#: The most history any declaration may ask for, matching the manifest's cap.
HISTORY_CEILING = 5000


async def _history(
    session: AsyncSession, workspace_id: uuid.UUID, limit: int
) -> list[dict[str, Any]]:
    """Recent decisions, newest first, for an annotator that learns from them.

    Newest first because a workspace's recent behaviour is what a suggestion
    should follow, and the cap keeps one call's payload bounded whatever the
    history holds.
    """
    rows = (
        await session.scalars(
            select(Transaction)
            .where(
                Transaction.workspace_id == workspace_id,
                Transaction.category_id.is_not(None),
            )
            .order_by(Transaction.date.desc())
            .limit(min(limit, HISTORY_CEILING))
        )
    ).all()
    return [
        {
            "description": row.description,
            "payee": row.payee,
            "category_id": str(row.category_id),
            "date": row.date.isoformat(),
        }
        for row in rows
    ]

#: The rows handed to a plugin per call, unless its manifest asks for fewer.
DEFAULT_BATCH = 200


async def annotations_for(
    session: AsyncSession,
    workspace_id: uuid.UUID,
    user_id: uuid.UUID,
    transaction_ids: list[uuid.UUID],
) -> list[AnnotationMark]:
    """Every installed plugin's markers for these rows."""
    rows = list(
        (
            await session.scalars(
                select(Transaction).where(
                    Transaction.workspace_id == workspace_id,
                    Transaction.id.in_(transaction_ids[:1000]),
                    # A row that already has a category has nothing to be
                    # suggested: the marker would only repeat what the row
                    # says, or worse, argue with it. The rule lives here rather
                    # than in each annotator so no plugin can draw a marker on
                    # a row somebody has already decided.
                    Transaction.category_id.is_(None),
                )
            )
        ).all()
    )
    if not rows:
        return []
    categories = {
        category.id: category.name
        for category in (
            await session.scalars(select(Category).where(Category.workspace_id == workspace_id))
        ).all()
    }

    installed = (
        await session.scalars(select(WorkspacePlugin).where(WorkspacePlugin.workspace_id == workspace_id))
    ).all()
    manifests = [
        (record, parse_manifest(record.manifest))
        for record in installed
        if record.manifest and parse_manifest(record.manifest).contributes.annotations
    ]
    if not manifests:
        # Nothing installed can draw a marker. On a dev instance the stub
        # stands in so the surface can be looked at; anywhere else a workspace
        # without the plugin pays nothing.
        return _stub_annotations(rows, categories) if get_settings().debug else []

    currency = (await session.get(User, user_id)) or None
    wanted = max((a.history for _, m in manifests for a in m.contributes.annotations), default=0)
    history = await _history(session, workspace_id, wanted) if wanted else []
    marks: list[AnnotationMark] = []
    for record, manifest in manifests:
        marks.extend(
            await _from_plugin(
                session,
                workspace_id,
                record,
                manifest,
                rows,
                categories,
                currency.primary_currency if currency else get_settings().default_currency,
                history=history,
            )
        )
    return marks


async def _from_plugin(
    session: AsyncSession,
    workspace_id: uuid.UUID,
    record: WorkspacePlugin,
    manifest: Manifest,
    rows: list[Transaction],
    categories: dict[uuid.UUID, str],
    currency: str,
    history: list[dict[str, Any]],
) -> list[AnnotationMark]:
    """One plugin's markers, or none if the runner can't run it right now.

    A broken plugin costs the markers it would have drawn and nothing else: the
    list has to keep rendering.
    """
    from app.plugins import runner

    if not runner.configured():
        return []
    mark_list: list[AnnotationMark] = []
    for annotation in manifest.contributes.annotations:
        params: dict[str, Any] = {
            "key": annotation.key,
            "today": app_today().isoformat(),
            "currency": currency,
            "rows": [
                {
                    "id": str(row.id),
                    "description": row.description,
                    "amount": float(row.amount),
                    "currency": row.currency,
                    "date": row.date.isoformat(),
                    "type": row.type,
                    "payee": row.payee,
                    "category_id": str(row.category_id) if row.category_id else None,
                }
                for row in rows[: annotation.batch or DEFAULT_BATCH]
            ],
            "categories": [
                {"id": str(category_id), "name": name} for category_id, name in categories.items()
            ],
        }
        if annotation.history:
            params["history"] = history[: annotation.history]
        securo = {
            "workspace_id": str(workspace_id),
            "annotation": annotation.key,
        }
        try:
            async with runner.RunnerClient() as client:
                payload = await client.call(
                    record.plugin_id,
                    annotation.METHOD,
                    params,
                    securo=securo,
                    commit=record.commit,
                )
        except (runner.RunnerUnavailable, runner.RunnerRefused) as exc:
            logger.warning("Couldn't ask %s for annotations: %s", record.plugin_id, exc)
            runner.reset_reachability_cache()
            return []
        mark_list.extend(
            parse_annotations(
                payload,
                known_transactions=[row.id for row in rows],
                known_categories=categories.keys(),
            )
        )
    return mark_list


#: Descriptions a stub marker can recognise, so a dev instance has something to
#: draw. Only used while DEBUG is on and no plugin is installed.
_STUB_KEYWORDS: list[tuple[tuple[str, ...], str]] = [
    (("countdown", "new world", "pak n save", "woolworths"), "Groceries"),
    (("z energy", "bp connect", "mobil", "gull"), "Transport"),
    (("spotify", "netflix", "disney"), "Subscriptions"),
    (("uber eats", "dominos", "hell pizza"), "Food & Dining"),
    (("chemist", "pharmacy"), "Health"),
    (("rebel sport", "mitre 10", "bunnings"), "Shopping"),
    (("city council", "rates"), "Housing"),
    (("swim school", "school"), "Education"),
]


def _stub_annotations(rows: list[Transaction], categories: dict[uuid.UUID, str]) -> list[AnnotationMark]:
    by_name = {name: category_id for category_id, name in categories.items()}
    marks: list[AnnotationMark] = []
    for row in rows:
        lowered = (row.description or "").lower()
        for words, category in _STUB_KEYWORDS:
            if category in by_name and any(word in lowered for word in words):
                marks.append(
                    AnnotationMark(
                        transaction_id=row.id,
                        label=category,
                        tone="attention",
                        tooltip=f"The stub annotator matched “{words[0]}” to {category}",
                        category_id=by_name[category],
                        category_name=category,
                    )
                )
                break
    return marks
