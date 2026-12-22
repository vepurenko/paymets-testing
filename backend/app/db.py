from sqlalchemy.exc import DBAPIError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import settings

engine = create_async_engine(
    settings.database_url,
    pool_size=settings.db_pool_size,
    max_overflow=settings.db_max_overflow,
    pool_timeout=3,
    pool_pre_ping=True,
    connect_args={
        "timeout": 5,
        "server_settings": {"lock_timeout": "3000", "statement_timeout": "10000"},
    },
)
Session = async_sessionmaker(engine, expire_on_commit=False)

# Соединение, ресурсы сервера, остановка сервера и отмена запроса, откат транзакции, lock_timeout.
TRANSIENT_SQLSTATE_PREFIXES = ("08", "53", "57", "40", "55P03")


def is_transient(exc: BaseException) -> bool:
    """Сбой базы, после которого тот же запрос имеет смысл повторить."""
    if isinstance(exc, (PoolTimeoutError, OSError)):
        return True
    if isinstance(exc, DBAPIError):
        sqlstate = getattr(exc.orig, "sqlstate", None) or ""
        return exc.connection_invalidated or sqlstate.startswith(TRANSIENT_SQLSTATE_PREFIXES)
    return False
