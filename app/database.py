from collections.abc import Iterator
from functools import lru_cache
import os

from sqlalchemy.engine import Engine
from sqlmodel import Session, create_engine

from app.config import get_settings


def _mysql_pool_options() -> dict[str, int]:
    def bounded(name: str, default: int, minimum: int, maximum: int) -> int:
        try:
            return max(minimum, min(maximum, int(os.getenv(name, str(default)))))
        except (TypeError, ValueError):
            return default

    return {
        "pool_size": bounded("DATABASE_POOL_SIZE", 5, 1, 20),
        "max_overflow": bounded("DATABASE_MAX_OVERFLOW", 5, 0, 20),
        "pool_timeout": bounded("DATABASE_POOL_TIMEOUT_SECONDS", 10, 1, 120),
    }


@lru_cache
def get_engine() -> Engine:
    settings = get_settings()

    # A failed database must degrade the local demo quickly instead of
    # keeping Uvicorn in lifespan startup for the driver’s platform default
    # (which can be tens of seconds on an unreachable host).
    connect_args = {}
    engine_options = {
        "echo": False,
        "pool_pre_ping": True,
        "pool_recycle": 3600,
        "connect_args": connect_args,
    }
    if settings.database_url.lower().startswith(("mysql://", "mysql+")):
        try:
            connect_timeout = max(1, min(30, int(os.getenv("DATABASE_CONNECT_TIMEOUT", "3"))))
        except (TypeError, ValueError):
            connect_timeout = 3
        connect_args = {"connect_timeout": connect_timeout}

        engine_options.update(_mysql_pool_options())
    engine_options["connect_args"] = connect_args
    return create_engine(settings.database_url, **engine_options)


def get_session() -> Iterator[Session]:
    with Session(get_engine()) as session:
        yield session
