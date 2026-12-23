from sqlalchemy import create_engine, text

from app.core.config import get_settings
from app.db.seed import seed_demo_data
from app.db.session import SessionLocal
from app.services.kinds import seed_builtin_kinds


def ensure_database() -> None:
    """Create the configured database, leaving all schema changes to Alembic."""
    settings = get_settings()
    server_engine = create_engine(
        settings.mysql_url(include_database=False),
        pool_pre_ping=True,
    )

    try:
        with server_engine.begin() as connection:
            database = server_engine.dialect.identifier_preparer.quote_identifier(
                settings.mysql_database
            )
            connection.execute(
                text(
                    f"CREATE DATABASE IF NOT EXISTS {database} "
                    "CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"
                )
            )
    finally:
        server_engine.dispose()


def init_db() -> None:
    ensure_database()
    # Catalog configuration is part of the application schema contract; it is
    # not user business data and is always safe to ensure idempotently.
    with SessionLocal() as db:
        seed_builtin_kinds(db, commit=True)
    if get_settings().seed_demo_data:
        seed_demo_data()
