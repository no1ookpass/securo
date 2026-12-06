"""CLI commands for managing the application."""
import asyncio
import sys
import uuid
from datetime import datetime, timezone

from sqlalchemy import select

from app.core.config import get_settings
from app.core.database import async_session_maker
from app.core.row_security import workspace_makers
from app.models.user import User


async def generate_recurring() -> None:
    """Generate pending recurring transactions for all users."""
    from app.core.app_clock import use_timezone
    from app.models.user import User as UserModel
    from app.services import recurring_transaction_service

    total = 0
    for maker in await workspace_makers(async_session_maker):
        async with maker() as session, use_timezone(session, fresh=True):
            result = await session.execute(select(UserModel))
            users = result.scalars().all()
            for user in users:
                count = await recurring_transaction_service.generate_pending(session, user.id)
                if count > 0:
                    print(f"Generated {count} transactions for {user.email}")
                    total += count
    print(f"Total generated: {total}")


async def create_user(email: str, password: str) -> None:
    """Create a new user with the given email and password."""
    from pwdlib import PasswordHash

    hasher = PasswordHash.recommended()

    async with async_session_maker() as session:
        # Check if user already exists
        result = await session.execute(select(User).where(User.email == email))
        existing = result.scalar_one_or_none()
        if existing:
            print(f"Error: User with email '{email}' already exists.")
            sys.exit(1)

        user = User(
            id=uuid.uuid4(),
            email=email,
            hashed_password=hasher.hash(password),
            password_set_at=datetime.now(timezone.utc),
            is_active=True,
            is_superuser=False,
            is_verified=True,
            preferences={
                "language": "pt-BR",
                "date_format": "DD/MM/YYYY",
                "timezone": "America/Sao_Paulo",
                "currency_display": "USD",
            },
        )
        session.add(user)
        await session.commit()
        print(f"User created successfully: {email}")


async def accounts_relabel(workspace_id: str | None = None) -> None:
    """Give synced accounts the "Institution - Account" label, without a re-sync.

    The sync used to label an account with just its institution, so every
    Kiwibank account read "Kiwibank". This rewrites only the labels the sync
    owns — empty ones and ones still exactly the bare institution name — and
    leaves anything a person typed alone. It touches no transactions and asks
    the provider for nothing.
    """
    from app.models.workspace import Workspace
    from app.services.connection_service import relabel_auto_account_names

    async with async_session_maker() as session:
        workspace_ids = (
            [uuid.UUID(workspace_id)]
            if workspace_id
            else list((await session.execute(select(Workspace.id))).scalars())
        )
        total = 0
        for ws_id in workspace_ids:
            updated = await relabel_auto_account_names(session, ws_id)
            print(f"workspace {ws_id}: relabelled {updated} account(s)")
            total += updated
        await session.commit()
        print(f"total relabelled: {total}")


async def connections_backfill(connection_id: str) -> None:
    """Re-read a connection's full history and import whatever is missing.

    A normal sync only looks back far enough to catch changes since the last
    one, so history an earlier (narrower) window skipped past is invisible to
    it forever. This asks every account on the connection from
    `FULL_HISTORY_SINCE` instead, through the ordinary sync path - the same
    dedupe, payee matching and rules any other sync gets.

    Safe to repeat: rows are matched on the provider's external id, so a second
    run imports nothing new.
    """
    from app.models.bank_connection import BankConnection
    from app.models.transaction import Transaction
    from app.services.connection_service import sync_connection
    from sqlalchemy import func

    async with async_session_maker() as session:
        connection = await session.get(BankConnection, uuid.UUID(connection_id))
        if connection is None:
            print(f"Error: no connection with id {connection_id}")
            sys.exit(1)

        before = await session.scalar(
            select(func.count(Transaction.id)).where(
                Transaction.workspace_id == connection.workspace_id,
                Transaction.source != "opening_balance",
            )
        )
        print(
            f"Connection {connection.id} ({connection.provider}/"
            f"{connection.institution_name}): {before} transactions before"
        )

        await sync_connection(
            session,
            connection.id,
            connection.workspace_id,
            connection.user_id,
            full_history=True,
        )

        after = await session.scalar(
            select(func.count(Transaction.id)).where(
                Transaction.workspace_id == connection.workspace_id,
                Transaction.source != "opening_balance",
            )
        )
        print(f"imported {after - before} new transactions; {after} now")
        await session.commit()
async def restamp_primary_amounts(email: str | None = None) -> None:
    """Rewrite stored primary amounts in each user's current display currency.

    Heals rows stamped before a display currency change (#1381). Safe to run
    again: the result depends only on the rows and the stored rates.
    """
    for maker in await workspace_makers(async_session_maker):
        await _restamp_in(maker, email)


async def _restamp_in(session_maker, email: str | None) -> None:
    from app.core.app_clock import use_timezone
    from app.services.primary_restamp_service import (
        fetch_missing_today_rates,
        restamp_user_primary_amounts,
    )

    async with session_maker() as session, use_timezone(session, fresh=True):
        stmt = select(User.id, User.email, User.preferences)
        if email is not None:
            stmt = stmt.where(User.email == email)
        users = (await session.execute(stmt)).all()
        if email is not None and not users:
            print(f"Error: no user with email '{email}'.")
            sys.exit(1)
        failed = 0
        for user_id, user_email, preferences in users:
            currency = (preferences or {}).get(
                "currency_display", get_settings().default_currency
            )
            try:
                await fetch_missing_today_rates(session, user_id, currency)
                stats = await restamp_user_primary_amounts(session, user_id)
                await session.commit()
            except Exception as error:
                # One user's failure must not leave the users after it unhealed.
                await session.rollback()
                failed += 1
                print(f"{user_email}: failed: {error}")
                continue
            print(f"{user_email}: {stats}")
        if failed:
            print(f"Error: {failed} of {len(users)} users failed.")
            sys.exit(1)


async def apply_row_security(role: str) -> None:
    """Grant an existing role what the app needs and cover the tables with the
    workspace policies (ADR 0043). Run as the owner of the tables."""
    from sqlalchemy import text

    import app.agents.models  # noqa: F401
    import app.models  # noqa: F401
    from app.core.database import Base, engine
    from app.core.row_security import covered_tables, setup_statements

    tables = dict(Base.metadata.tables)
    async with engine.begin() as conn:
        attributes = (await conn.execute(
            text("SELECT rolsuper OR rolbypassrls FROM pg_roles WHERE rolname = :r"), {"r": role}
        )).one_or_none()
        if attributes is None or attributes[0]:
            print(f"Error: '{role}' must be an existing role without SUPERUSER or BYPASSRLS.")
            sys.exit(1)
        schema = await conn.scalar(text("SELECT current_schema()"))
        quote = conn.dialect.identifier_preparer.quote
        for statement in setup_statements(tables, role, schema, quote):
            await conn.exec_driver_sql(statement)
    print(f"{len(covered_tables(tables))} tables covered for role '{role}'.")


def main() -> None:
    if len(sys.argv) < 2:
        print("Usage:")
        print("  python -m app.cli create-user <email> <password>")
        print("  python -m app.cli generate-recurring")
        print("  python -m app.cli connections-backfill <connection_id>")
        print("  python -m app.cli accounts-relabel [workspace_id]")
        print("  python -m app.cli restamp-primary-amounts [email]")
        print("  python -m app.cli apply-row-security <role>")
        sys.exit(1)

    command = sys.argv[1]

    if command == "create-user":
        if len(sys.argv) != 4:
            print("Usage: python -m app.cli create-user <email> <password>")
            sys.exit(1)
        email, password = sys.argv[2], sys.argv[3]
        asyncio.run(create_user(email, password))
    elif command == "generate-recurring":
        asyncio.run(generate_recurring())
    elif command == "connections-backfill":
        if len(sys.argv) != 3:
            print("Usage: python -m app.cli connections-backfill <connection_id>")
            sys.exit(1)
        asyncio.run(connections_backfill(sys.argv[2]))
    elif command == "accounts-relabel":
        asyncio.run(
            accounts_relabel(sys.argv[2] if len(sys.argv) > 2 else None)
        )
    elif command == "restamp-primary-amounts":
        asyncio.run(restamp_primary_amounts(sys.argv[2] if len(sys.argv) > 2 else None))
    elif command == "apply-row-security" and len(sys.argv) == 3:
        asyncio.run(apply_row_security(sys.argv[2]))
    else:
        print(f"Unknown command: {command}")
        print(
            "Available commands: create-user, generate-recurring,"
            " connections-backfill, accounts-relabel,"
            " restamp-primary-amounts, apply-row-security <role>"
        )
        sys.exit(1)


if __name__ == "__main__":
    main()
