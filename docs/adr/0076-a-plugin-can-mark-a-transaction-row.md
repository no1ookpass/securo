# 0076. A plugin can mark a transaction row, and the person decides

- Status: Proposed
- Date: 2026-12-06
- Extends: [0015](0015-plugin-system.md), [0023](0023-providers-are-plugins.md)

## Context

Plugins already contribute data (categories, rules), code that runs against a
connection (integrations), and pages the browser draws from a computed view
(themes, reports, widgets). None of them can say something about an *individual
row* while the person is looking at the list. A categoriser, for instance, has
to file every row itself, or open a queue somewhere the person has to remember
to visit; either way the decision leaves the place the row is read.

What is missing is a way to say "this row looks like Groceries, here is why",
without giving a plugin the ability to write, and without letting a plugin put
markup, a script or a remote image into the transactions list.

## Decision

- A plugin may contribute **annotations**. Each declares a `key`, a `name`, a
  `description`, a `batch` (the most rows it is asked about in one call, 200 by
  default) and optionally a `history` (how many earlier categorised rows it is
  given, 0 by default).
- The plugin's method is `annotate`. Securo hands it the rows the viewer is
  looking at in one call, the workspace's categories, and — only when the
  manifest asks for it — the most recent categorised rows, newest first, capped
  at 5,000. It answers with one marker per row it has something to say about.
- A marker is **data**: a `transaction_id`, a short `label`, a `tone` from four
  Securo knows how to draw (`neutral`, `info`, `attention`, `positive`), an
  optional `tooltip`, and optionally the `category_id` and `category_name` it is
  proposing. Nothing in a marker is markup, a URL or a script: Securo draws it
  with its own component, the same discipline as a report view applied to a row.
- The parser drops what it cannot trust instead of refusing the batch: a marker
  for a row that was not asked about, a second marker for the same row, and a
  category id the workspace does not have (the marker survives, the category
  goes). One call draws at most 500 markers.
- **A row that already has a category is never sent.** The rule lives in the
  service, not in each plugin, so no annotator can draw a marker on a row
  somebody has already filed, or argue with a decision already made.
- A marker carrying a category is accepted through the ordinary transaction
  update (`PATCH /api/transactions/{id}` with `category_id`): the plugin
  proposes, the person clicks, Securo writes. A plugin never writes, and the
  accept path is the same one the rest of the app uses.
- `GET /api/annotations?transaction_ids=…` answers for the rows asked about and
  nothing else. It sits outside `/api/plugins`, which is not mounted when
  plugins are off: a workspace without plugins gets an empty list rather than a
  404 the list would have to special-case. It is closed to access tokens until
  mapped, as every new route is (ADR 0012).
- Annotations run the plugin's code, so a manifest contributing one needs a
  `runtime` and joins `CODE_KINDS`: the runner, the egress proxy and the
  consent step that go with any code a plugin ships.
- A plugin that cannot be reached costs the markers it would have drawn and
  nothing else. The list keeps rendering.

## Consequences

- The cost of a page is one call into the runner, not one per row, and a
  workspace with no annotating plugin pays a single request that answers `[]`.
- An annotator only sees what it is given. One that learns from history is
  bounded by the `history` window, and rows outside it stop counting: the
  plugin's own documentation has to say so.
- The list refetches a moment after an accept; until it does, the client hides
  the marker it just accepted rather than leaving a click that looks ignored.
- Markers are per row, so a plugin that wants to change a page still wants a
  widget instead.

## Enforced by

`backend/tests/test_plugin_annotations.py`: the parser keeps a marker it asked
for and drops one for a row nobody asked about, keeps one marker per row, keeps
a marker whose category is unknown but drops the category, draws nothing from an
answer that is not a list, and caps a flood; the service asks about nothing when
given no ids, never sends a row that already has a category, and sends history
only when the manifest declares it. `backend/tests/api_contract/baseline.json`:
the route answers 401 unauthenticated and 200 for a member.
