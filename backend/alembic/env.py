"""Alembic migration environment configured for SQLAlchemy 2 and PostGIS."""

from logging.config import fileConfig

from alembic import context
from geoalchemy2 import alembic_helpers
from sqlalchemy import engine_from_config, pool, text

import app.models  # noqa: F401
from app.core.config import get_settings
from app.database.base import Base

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name, disable_existing_loggers=False)

target_metadata = Base.metadata

_IGNORED_SCHEMAS = {"tiger", "tiger_data", "topology"}
_IGNORED_PUBLIC_TABLES = {
    "spatial_ref_sys",
    "geometry_columns",
    "geography_columns",
    "raster_columns",
    "raster_overviews",
    "layer",
    "topology",
}
_dynamic_ignored_tables: set[str] = set()


def _load_extension_tables(connection) -> set[str]:
    """Collect PostGIS, tiger, and topology system table names from PostgreSQL catalogs."""
    rows = connection.execute(
        text(
            """
            SELECT tablename
            FROM pg_tables
            WHERE schemaname IN ('tiger', 'tiger_data', 'topology')
            UNION
            SELECT c.relname
            FROM pg_class c
            JOIN pg_depend d ON d.objid = c.oid AND d.deptype = 'e'
            JOIN pg_extension e ON e.oid = d.refobjid
            WHERE e.extname IN ('postgis', 'postgis_tiger_geocoder', 'postgis_topology')
              AND c.relkind IN ('r', 'p', 'v', 'm')
            """
        )
    )
    return {row[0] for row in rows}


def include_object(obj, name, type_, reflected, compare_to):
    """Exclude PostGIS, tiger, and topology extension objects from autogenerate."""
    schema = getattr(obj, "schema", None)
    if schema in _IGNORED_SCHEMAS:
        return False
    if type_ == "table" and (name in _IGNORED_PUBLIC_TABLES or name in _dynamic_ignored_tables):
        return False
    if type_ == "index":
        table = getattr(obj, "table", None)
        if table is not None and (
            getattr(table, "schema", None) in _IGNORED_SCHEMAS
            or table.name in _IGNORED_PUBLIC_TABLES
            or table.name in _dynamic_ignored_tables
        ):
            return False
    return alembic_helpers.include_object(obj, name, type_, reflected, compare_to)


def _get_database_url() -> str:
    """Resolve database URL from Alembic config override or application settings."""
    configured = config.get_main_option("sqlalchemy.url")
    if configured:
        return configured
    return get_settings().DATABASE_URL


def run_migrations_offline() -> None:
    """Run migrations in offline mode."""
    url = _get_database_url()
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        include_object=include_object,
        render_item=alembic_helpers.render_item,
        process_revision_directives=alembic_helpers.writer,
        compare_type=True,
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Run migrations in online mode."""
    section = config.get_section(config.config_ini_section, {})
    section["sqlalchemy.url"] = _get_database_url()

    connectable = engine_from_config(
        section,
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )

    with connectable.connect() as connection:
        _dynamic_ignored_tables.clear()
        _dynamic_ignored_tables.update(_load_extension_tables(connection))
        # End the autobegin read transaction so Alembic owns and commits its DDL transaction.
        connection.rollback()

        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            include_object=include_object,
            render_item=alembic_helpers.render_item,
            process_revision_directives=alembic_helpers.writer,
            compare_type=True,
        )

        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
