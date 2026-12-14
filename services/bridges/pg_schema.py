"""PostgreSQL schema selection for the shared Matrix LAN database.

Every bridge uses the same database and role. BRIDGE_DB_SCHEMA names the
schema that holds that bridge's tables; it is applied through search_path.
"""
import os
import re

_NAME = re.compile(r"[a-z][a-z0-9_]{0,62}")
TIMEOUTS = "-c statement_timeout=10000 -c lock_timeout=5000"


def schema_from_env():
    """Return the configured schema name, or None to use the connection default."""
    name = os.getenv("BRIDGE_DB_SCHEMA")
    if not name:
        return None
    if not _NAME.fullmatch(name):
        raise ValueError("Invalid BRIDGE_DB_SCHEMA")
    return name


def connection_options(schema=None, timeouts=TIMEOUTS):
    """libpq ``options`` value: query timeouts plus an optional search_path."""
    if schema is None:
        return timeouts
    if not _NAME.fullmatch(schema):
        raise ValueError("Invalid schema name")
    return f"{timeouts} -c search_path={schema}"
