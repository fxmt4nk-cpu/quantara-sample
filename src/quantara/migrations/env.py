from alembic import context
from dotenv import load_dotenv
from sqlalchemy import create_engine
from sqlalchemy.pool import NullPool

from quantara.database import database_url

load_dotenv()

config = context.config


def run_migrations_offline() -> None:
    context.configure(
        url=database_url().render_as_string(hide_password=False),
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        version_table_schema="public",
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    engine = create_engine(database_url(), poolclass=NullPool)
    with engine.connect() as connection:
        connection.exec_driver_sql("SET ROLE quantara_owner")
        connection.exec_driver_sql(
            "CREATE TABLE IF NOT EXISTS public.alembic_version (version_num VARCHAR(64) PRIMARY KEY)"
        )
        connection.exec_driver_sql(
            "ALTER TABLE public.alembic_version ALTER COLUMN version_num TYPE VARCHAR(64)"
        )
        connection.commit()
        context.configure(connection=connection, version_table_schema="public")
        with context.begin_transaction():
            context.run_migrations()
    engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
