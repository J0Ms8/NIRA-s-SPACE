import argparse
import asyncio
import os
import sys

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config.settings import get_settings
from app.gateway.auth.security import hash_password
from app.observability.audit import write_audit_log
from app.storage.db import create_engine_and_sessionmaker
from app.storage.models import User


async def bootstrap_admin_user(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    email: str,
    password: str,
    force_promote: bool = False,
) -> User:
    """Create the initial administrator user or optionally promote a designated account."""
    normalized = email.strip().lower()
    if len(password) < 12:
        raise ValueError("Administrator password must be at least 12 characters long")

    async with session_factory() as db:
        admin_count = await db.scalar(
            select(func.count()).select_from(User).where(User.role == "admin")
        )
        existing = await db.scalar(select(User).where(User.email == normalized))
        if (admin_count or 0) > 0 and not force_promote:
            raise RuntimeError(
                "An administrator account already exists (pass --force-promote to override)"
            )

        if existing is not None:
            if not force_promote and (admin_count or 0) > 0:
                raise RuntimeError("User exists and an administrator is already present")
            existing.role = "admin"
            existing.is_active = True
            existing.password_hash = hash_password(password)
            user = existing
        else:
            user = User(
                email=normalized,
                password_hash=hash_password(password),
                role="admin",
                is_active=True,
            )
            db.add(user)
            await db.flush()

        await write_audit_log(
            db,
            action="auth.bootstrap_admin",
            resource_type="user",
            resource_id=str(user.id),
            status="success",
            user_id=user.id,
            details={"method": "cli", "force_promote": force_promote},
        )
        await db.commit()
        return user


async def _run_cli(args: argparse.Namespace) -> int:
    email = args.email or os.getenv("BOOTSTRAP_ADMIN_EMAIL", "")
    password = args.password or os.getenv("BOOTSTRAP_ADMIN_PASSWORD", "")
    if not email or not password:
        print(
            "Error: provide --email/--password or BOOTSTRAP_ADMIN_EMAIL/BOOTSTRAP_ADMIN_PASSWORD",
            file=sys.stderr,
        )
        return 2

    settings = get_settings()
    engine, session_factory = create_engine_and_sessionmaker(settings.database_url)
    try:
        user = await bootstrap_admin_user(
            session_factory,
            email=email,
            password=password,
            force_promote=args.force_promote,
        )
        print(f"Bootstrapped admin user id={user.id} email={user.email}")
        return 0
    finally:
        await engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description="NIRA SPACE controlled administrator bootstrap")
    parser.add_argument("--email", help="Administrator email")
    parser.add_argument("--password", help="Administrator password (>=12 chars)")
    parser.add_argument(
        "--force-promote",
        action="store_true",
        help="Allow promoting/creating admin even if another admin exists",
    )
    args = parser.parse_args()
    raise SystemExit(asyncio.run(_run_cli(args)))


if __name__ == "__main__":
    main()
