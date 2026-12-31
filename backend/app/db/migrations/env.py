from logging.config import fileConfig

from alembic import context
from sqlalchemy import create_engine, pool

from app.config import MigrationSettings

if context.config.config_file_name is not None:
    fileConfig(context.config.config_file_name, disable_existing_loggers=False)

if context.is_offline_mode():
    raise SystemExit("Offline migrations are not supported.")

# psycopg works in sync mode with the same kind of URL the app uses.
url = MigrationSettings().migration_database_url.get_secret_value()
engine = create_engine(url, poolclass=pool.NullPool)
with engine.connect() as connection:
    context.configure(connection=connection, target_metadata=None)
    with context.begin_transaction():
        context.run_migrations()
