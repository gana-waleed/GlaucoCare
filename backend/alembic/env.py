"""Alembic's entry point: which database to migrate and which tables the models describe.

The address is taken, in this order, from: the caller (app/db/migrate.py passes it in), the
environment variable GLAUCOCARE_DATABASE_URL, the file backend/.env, and last the development default.
"""
from logging.config import fileConfig

from alembic import context
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.core.config import Settings
from app.db.session import make_engine
from app.models import Base

config = context.config
if config.config_file_name and config.attributes.get("configure_logging", True):
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


class DatabaseSetting(BaseSettings):
    """Only the address. The full Settings class also demands the JWT secret, which a migration does not need."""
    model_config = SettingsConfigDict(env_file=".env", env_prefix="GLAUCOCARE_", extra="ignore")
    database_url: str = Settings.model_fields["database_url"].default


def database_url() -> str:
    return config.get_main_option("sqlalchemy.url") or DatabaseSetting().database_url


def run_offline() -> None:
    """Print the SQL instead of running it: alembic upgrade head --sql"""
    url = database_url()
    context.configure(url=url, target_metadata=target_metadata, literal_binds=True, compare_type=True,
                      render_as_batch=url.startswith("sqlite"))
    with context.begin_transaction():
        context.run_migrations()


def run_online() -> None:
    engine = make_engine(database_url())
    with engine.connect() as connection:
        # SQLite cannot alter a column in place; "batch" mode rebuilds the table instead.
        context.configure(connection=connection, target_metadata=target_metadata, compare_type=True,
                          render_as_batch=connection.dialect.name == "sqlite")
        with context.begin_transaction():
            context.run_migrations()
    engine.dispose()


if context.is_offline_mode():
    run_offline()
else:
    run_online()
