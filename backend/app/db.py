"""Database engine and session factory.

The engine is created lazily so tests can point the app at a different database before first use.

There are few connections (ten per process) and many requests. So a connection is borrowed for one unit of work inside
one thread, and given back before the code waits for anything else: a model, an MCP call, a free thread, or the client.
A request that kept its connection until the end would, with enough users at once, stop the whole server.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager, nullcontext
from typing import Any

import anyio
from sqlalchemy import Engine, create_engine, event
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import NullPool, StaticPool

from app.config import get_settings

_engine: Engine | None = None
_session_factory: sessionmaker[Session] | None = None
# An in-memory database (tests, evaluations) has one connection for all threads. Two units of work at once would commit or
# undo each other's changes, so there they take turns. Postgres gives every unit a connection of its own.
_turns = threading.RLock()


def _build_engine(url: str) -> Engine:
    settings = get_settings()
    if url.startswith("sqlite"):
        kwargs: dict = {"connect_args": {"check_same_thread": False}}
        if ":memory:" in url or url in ("sqlite://", "sqlite:///"):
            kwargs["poolclass"] = StaticPool
        engine = create_engine(url, **kwargs)

        @event.listens_for(engine, "connect")
        def _enable_sqlite_fk(dbapi_conn, _record):  # pragma: no cover - trivial
            cursor = dbapi_conn.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

        return engine
    # Behind PgBouncer (Neon's pooled address) two statements may run on different server connections, so statements
    # prepared on one of them must not be relied on.
    connect_args = {"prepare_threshold": None, "connect_timeout": 10}
    if settings.db_pool == "null":
        return create_engine(url, poolclass=NullPool, connect_args=connect_args)
    # pre_ping and recycle replace connections that the database closed while it was asleep. "Last in, first out" uses the
    # newest connection first, so after a pause one connection is renewed, and not all of them in turn.
    return create_engine(url, pool_pre_ping=True, pool_recycle=240, pool_use_lifo=True, pool_size=5, max_overflow=5,
                         connect_args=connect_args)


def configure_engine(url: str | None = None) -> Engine:
    """(Re)create the engine. Called on first use, and by tests to swap databases."""
    global _engine, _session_factory
    if _engine is not None:
        _engine.dispose()
    _engine = _build_engine(url or get_settings().sqlalchemy_url)
    _session_factory = sessionmaker(bind=_engine, expire_on_commit=False)
    return _engine


def get_engine() -> Engine:
    if _engine is None:
        configure_engine()
    assert _engine is not None
    return _engine


def session_factory() -> sessionmaker[Session]:
    if _session_factory is None:
        configure_engine()
    assert _session_factory is not None
    return _session_factory


@contextmanager
def session_scope() -> Iterator[Session]:
    """One unit of work: commit on success, roll back on error."""
    with _turns if isinstance(get_engine().pool, StaticPool) else nullcontext():
        session = session_factory()()
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()


def insert_or(session: Session, table: Any) -> Any:
    """An INSERT that can say what to do if the row exists. "Look first, then insert" fails when two requests look at once."""
    dialect = postgresql if session.get_bind().dialect.name == "postgresql" else sqlite
    return dialect.insert(table)


async def in_session[T](work: Callable[..., T], *args: Any) -> T:
    """For async code: one unit of work, `work(session, *args)`, in a worker thread so the event loop never waits."""

    def unit() -> T:
        with session_scope() as session:
            return work(session, *args)

    return await anyio.to_thread.run_sync(unit)
