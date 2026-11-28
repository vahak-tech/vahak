"""Run the Alembic migrations shipped inside the package."""

from pathlib import Path

from alembic import command
from alembic.config import Config as AlembicConfig
from sqlalchemy import create_engine

SCRIPTS = Path(__file__).parent / "migrations"


def upgrade(database_path: Path, revision: str = "head") -> None:
    database_path.parent.mkdir(parents=True, exist_ok=True)
    # A plain connection leaves foreign keys off, which SQLite batch mode needs
    # when it rebuilds a table. They are checked once the upgrade finishes.
    engine = create_engine(f"sqlite:///{database_path}")
    try:
        with engine.connect() as connection:
            config = AlembicConfig()
            config.set_main_option("script_location", str(SCRIPTS))
            config.attributes["connection"] = connection
            command.upgrade(config, revision)
            broken = connection.exec_driver_sql("PRAGMA foreign_key_check").fetchall()
            if broken:
                raise RuntimeError(f"foreign key check failed after migrating: {broken[:5]}")
            connection.commit()
    finally:
        engine.dispose()
