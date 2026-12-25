from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker


class Base(DeclarativeBase):
    pass


def make_session_factory(url: str):
    """Демо каждый раз стартует с чистой базы: имитации внешних систем живут в памяти."""
    from . import models  # noqa: F401  (регистрирует таблицы)

    engine = create_engine(url, connect_args={"check_same_thread": False, "timeout": 15})
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    return sessionmaker(engine, expire_on_commit=False)
