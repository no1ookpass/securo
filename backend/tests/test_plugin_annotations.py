"""What a plugin's markers may say, and what Securo refuses to draw.

Two layers: the parser, which decides what survives a plugin's answer, and the
service, which decides what a plugin is asked about at all. The rule that a
row somebody has already categorised is never asked about lives in the service,
not in each plugin, so it is tested through the service.
"""

from __future__ import annotations

import uuid

import pytest

from app.plugins import runner
from app.plugins.annotation_view import MAX_ANNOTATIONS, parse_annotations
from app.services import plugin_annotation_service

PLUGIN = "example/annotator"
COMMIT = "a" * 40


def _manifest(history: int = 0) -> dict:
    return {
        "id": PLUGIN,
        "name": "Annotator",
        "description": "Marks rows",
        "version": "1.0.0",
        "repository": "https://github.com/example/annotator",
        "license": "AGPL-3.0-only",
        "min_securo_version": "0.24.0",
        "runtime": {"entrypoint": "annotator:plugin"},
        "contributes": {
            "annotations": [
                {"key": "suggest", "name": "Suggestion", "batch": 200, "history": history}
            ]
        },
    }


class _FakeRunner:
    """Stands in for the plugin runner, so nothing leaves the process."""

    def __init__(self, payload: list[dict], seen: list[dict]):
        self.payload = payload
        self.seen = seen

    async def __aenter__(self) -> _FakeRunner:
        return self

    async def __aexit__(self, *exc: object) -> bool:
        return False

    async def call(self, plugin_id, method, params, *, securo=None, commit=None):
        self.seen.append(params)
        return self.payload


def test_the_parser_keeps_a_marker_it_asked_for():
    row, category = uuid.uuid4(), uuid.uuid4()
    marks = parse_annotations(
        [
            {
                "transaction_id": str(row),
                "label": "Groceries",
                "tone": "attention",
                "tooltip": "2 of 2 earlier decisions agree",
                "category_id": str(category),
                "category_name": "Groceries",
            }
        ],
        known_transactions=[row],
        known_categories=[category],
    )
    assert [(m.transaction_id, m.label, m.category_id) for m in marks] == [(row, "Groceries", category)]


def test_the_parser_drops_a_marker_for_a_row_nobody_asked_about():
    assert parse_annotations(
        [{"transaction_id": str(uuid.uuid4()), "label": "Groceries"}],
        known_transactions=[uuid.uuid4()],
    ) == []


def test_the_parser_keeps_one_marker_per_row():
    row = uuid.uuid4()
    marks = parse_annotations(
        [
            {"transaction_id": str(row), "label": "First"},
            {"transaction_id": str(row), "label": "Second"},
        ],
        known_transactions=[row],
    )
    assert [m.label for m in marks] == ["First"]


def test_a_category_from_elsewhere_is_dropped_but_the_marker_stays():
    # The accept button must never write an id the workspace cannot file under.
    row = uuid.uuid4()
    marks = parse_annotations(
        [{"transaction_id": str(row), "label": "Groceries", "category_id": str(uuid.uuid4())}],
        known_transactions=[row],
        known_categories=[uuid.uuid4()],
    )
    assert len(marks) == 1
    assert marks[0].category_id is None
    assert marks[0].category_name is None


def test_a_plugin_that_answers_a_different_question_draws_nothing():
    assert parse_annotations({"markers": []}, known_transactions=[uuid.uuid4()]) == []


def test_a_flood_is_capped():
    rows = [uuid.uuid4() for _ in range(MAX_ANNOTATIONS + 50)]
    marks = parse_annotations(
        [{"transaction_id": str(row), "label": "x"} for row in rows],
        known_transactions=rows,
    )
    assert len(marks) == MAX_ANNOTATIONS


@pytest.mark.asyncio
async def test_no_ids_is_no_call(session, test_workspace, test_user, monkeypatch):
    seen: list[dict] = []
    monkeypatch.setattr(runner, "configured", lambda: True)
    monkeypatch.setattr(runner, "RunnerClient", lambda: _FakeRunner([], seen))

    marks = await plugin_annotation_service.annotations_for(session, test_workspace.id, test_user.id, [])

    assert marks == []
    assert seen == []


@pytest.mark.asyncio
async def test_a_row_that_already_has_a_category_is_never_asked_about(
    session, test_workspace, test_user, test_transactions, monkeypatch
):
    from app.models.workspace_plugin import WorkspacePlugin

    session.add(
        WorkspacePlugin(
            workspace_id=test_workspace.id,
            plugin_id=PLUGIN,
            name={"en": "Annotator"},
            version="1.0.0",
            commit=COMMIT,
            manifest=_manifest(),
        )
    )
    await session.commit()

    filed = next(tx for tx in test_transactions if tx.category_id is not None)
    open_row = next(tx for tx in test_transactions if tx.category_id is None)
    seen: list[dict] = []
    payload = [{"transaction_id": str(open_row.id), "label": "Groceries"}]
    monkeypatch.setattr(runner, "configured", lambda: True)
    monkeypatch.setattr(runner, "RunnerClient", lambda: _FakeRunner(payload, seen))

    marks = await plugin_annotation_service.annotations_for(
        session, test_workspace.id, test_user.id, [filed.id, open_row.id]
    )

    assert [m.transaction_id for m in marks] == [open_row.id]
    assert [row["id"] for row in seen[0]["rows"]] == [str(open_row.id)]


@pytest.mark.asyncio
async def test_history_is_sent_only_when_the_manifest_asks(
    session, test_workspace, test_user, test_transactions, monkeypatch
):
    from app.models.workspace_plugin import WorkspacePlugin

    record = WorkspacePlugin(
        workspace_id=test_workspace.id,
        plugin_id=PLUGIN,
        name={"en": "Annotator"},
        version="1.0.0",
        commit=COMMIT,
        manifest=_manifest(history=0),
    )
    session.add(record)
    await session.commit()

    open_row = next(tx for tx in test_transactions if tx.category_id is None)
    seen: list[dict] = []
    payload = [{"transaction_id": str(open_row.id), "label": "Groceries"}]
    monkeypatch.setattr(runner, "configured", lambda: True)
    monkeypatch.setattr(runner, "RunnerClient", lambda: _FakeRunner(payload, seen))

    await plugin_annotation_service.annotations_for(
        session, test_workspace.id, test_user.id, [open_row.id]
    )
    assert "history" not in seen[-1]

    # The same plugin, asking for history: it gets the decisions, not the rows.
    record.manifest = _manifest(history=10)
    await session.commit()
    await plugin_annotation_service.annotations_for(
        session, test_workspace.id, test_user.id, [open_row.id]
    )
    assert "history" in seen[-1]
    assert all("category_id" in entry for entry in seen[-1]["history"])
