# 0076. A goal can mean a slice of net worth, and a new tracking kind needs no migration

- Status: Accepted
- Date: 2026-12-04
- Extends: [0011](0011-logic-lives-in-services.md)

## Context

A goal tracked one of: nothing (manual), one account, one asset, one wallet (an asset group), or net worth. None of those expresses the number people actually plan with. Net worth counts the car and the house they live in, which a saver would never sell to fund a deposit, and it also subtracts card debt, so it moves for reasons that are not saving. One account is too narrow — a deposit gets built in more than one place — and a wallet holds assets only, so it cannot see a savings account at all.

Collections already describe "some accounts plus some wallets", and net worth can already be computed for a subset: `GET /api/reports/net-worth` and `GET /api/dashboard/summary` both take `account_ids` and `asset_group_ids`. Only the goal could not point at a subset.

## Decision

- A goal may track a **collection**: `tracking_type = "collection"`, and its amount is the collection's open accounts at today's balance (each shared credit line's cards counted once, as net worth does) plus the assets in its wallets, valued today. An empty wallet list means the collection has no wallets, not "all assets".
- The link is stored in `goals.metadata_json["collection_id"]`, **not in a new column**. A new way to track something is not worth a migration that collides with every upstream merge. The API still carries `collection_id` and `collection_name` as first-class fields; `goal_service.goal_collection_id` is the only reader and `_write_collection_link` the only writer, so the JSON key cannot spread.
- Nothing about net worth changes. Narrowing a goal to a collection is a view of the same accounts and assets, and the global figure keeps counting the car.
- The collection is validated against the goal's workspace on create and update, like every other linked target. There is no foreign key, so a deleted collection leaves the goal holding its last stored amount rather than failing.

## Consequences

- A household can say "this goal is the part of net worth I would actually sell" and keep an honest net worth at the same time.
- The link is untyped state in JSON: a bad value reads as no link instead of raising, and deleting a collection does not tidy up goals pointing at it.
- Adding another tracking kind (an asset type, a tag) costs no schema change, which is the point.

## Enforced by

`backend/tests/test_goal_current_amount.py::test_collection_goal_counts_its_accounts_and_wallets_only`: a collection goal counts the account it names and its wallet's asset, leaves out an account it does not name, reports the collection's name, and leaves a net worth goal in the same workspace counting everything.
