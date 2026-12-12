from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config as AlembicConfig
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect

from vahak.migrate import SCRIPTS, upgrade
from vahak.models import Base

NOT_BEFORE_THE_DEADLINE = {
    "licences",
}


def test_upgrade_from_empty_matches_the_models(tmp_path):
    path = tmp_path / "v.db"
    upgrade(path)
    engine = create_engine(f"sqlite:///{path}")
    with engine.connect() as connection:
        context = MigrationContext.configure(connection, opts={"compare_type": False})
        assert compare_metadata(context, Base.metadata) == []
        tables = set(inspect(connection).get_table_names()) - {"alembic_version"}
    assert tables == set(Base.metadata.tables)
    assert not tables & NOT_BEFORE_THE_DEADLINE


def test_migrations_in_order():
    config = AlembicConfig()
    config.set_main_option("script_location", str(SCRIPTS))
    revisions = [r.revision for r in ScriptDirectory.from_config(config).walk_revisions()]
    assert revisions[::-1] == [
        "0001",
        "0002",
        "0003",
        "0004",
        "0005",
        "0006",
        "0007",
        "0008",
        "0009",
        "0010",
        "0011",
        "0012",
        "0013",
    ]


def test_downgrade_and_upgrade_again(tmp_path):
    path = tmp_path / "v.db"
    upgrade(path)
    engine = create_engine(f"sqlite:///{path}")
    with engine.connect() as connection:
        config = AlembicConfig()
        config.set_main_option("script_location", str(SCRIPTS))
        config.attributes["connection"] = connection
        command.downgrade(config, "base")
        connection.commit()
        assert inspect(connection).get_table_names() == ["alembic_version"]
    upgrade(path)


def test_every_tenant_table_has_org_id_and_composite_keys():
    exempt = {"orgs", "rate_limit_state", "instance_settings"}
    for name, table in Base.metadata.tables.items():
        if name in exempt:
            assert "org_id" not in table.columns, name
            continue
        assert "org_id" in table.columns, name
        for fk in table.foreign_key_constraints:
            if fk.referred_table.name != "orgs":
                assert [c.name for c in fk.columns][0] == "org_id", (name, fk.name)
