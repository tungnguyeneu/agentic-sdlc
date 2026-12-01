"""Engine and session helpers. Services flush; callers own the transaction via session_scope()."""

import logging
from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker


def make_engine(url: str) -> Engine:
    """Create an engine. Never connects until first use.

    The OpenHands SDK sets every existing logger to INFO when it is imported, which would log every SQL statement;
    SQLAlchemy's own default is WARNING."""
    logging.getLogger("sqlalchemy").setLevel(logging.WARNING)
    return create_engine(url, pool_pre_ping=True)


def make_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(engine, expire_on_commit=False)


@contextmanager
def session_scope(factory: sessionmaker[Session]) -> Iterator[Session]:
    """Commit on success, roll back and re-raise on error."""
    session = factory()
    try:
        yield session
        session.commit()
    except BaseException:
        session.rollback()
        raise
    finally:
        session.close()
