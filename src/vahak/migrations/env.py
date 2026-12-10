from alembic import context

from vahak.models import Base

if context.is_offline_mode():
    url = context.config.get_main_option("sqlalchemy.url")
    dialect_name = "sqlite" if (url or "").startswith("sqlite") else "postgresql"
    context.configure(
        url=url,
        target_metadata=Base.metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        render_as_batch=(dialect_name == "sqlite"),
    )
    with context.begin_transaction():
        context.run_migrations()
else:
    connection = context.config.attributes["connection"]
    context.configure(
        connection=connection,
        target_metadata=Base.metadata,
        render_as_batch=(connection.dialect.name == "sqlite"),
    )
    with context.begin_transaction():
        context.run_migrations()
