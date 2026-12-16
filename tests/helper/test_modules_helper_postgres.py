import pytest
from sqlalchemy import Column, Integer, String, delete, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, declarative_base, sessionmaker
from sqlalchemy.sql import functions

from pypepper.helper.db import postgres

pytestmark = pytest.mark.requires_postgres

Base = declarative_base()


class Animals(Base):
    __tablename__ = "animals"

    id = Column(Integer, primary_key=True)
    name = Column(String)
    color = Column(String)

    def __repr__(self) -> str:
        return f"Animals(id={self.id!r}, name={self.name!r}, color={self.color!r})"


def test_all():
    cat1 = Animals(name="cat", color="white")
    cat2 = Animals(name="cat", color="black")
    cat3 = Animals(name="cat", color="yellow")

    engine = postgres.connect(
        postgres.Config(
            uri="postgresql+psycopg://postgres:example@localhost:5432/mock_pypepper",
        )
    )
    assert engine.closed is False
    session = sessionmaker(engine)
    try:
        assert postgres.ping(engine) is True

        with session() as cleanup_sess, cleanup_sess.begin():
            cleanup_sess.execute(delete(Animals))

        with session() as session1, session1.begin():
            session1.add_all([cat1, cat2])
            blacks = list(session1.scalars(select(Animals).where(Animals.color.in_(["black"]))))
            assert len(blacks) == 1
            assert blacks[0].name == "cat"

        with Session(engine) as session2:
            session2.add_all([cat3])
            session2.commit()
            yellows = list(session2.scalars(select(Animals).where(Animals.color.in_(["yellow"]))))
            assert len(yellows) == 1

        with session() as session3, session3.begin():
            session3.execute(update(Animals).filter_by(color="black").values(color="white"))

        with session() as session4:
            whites = session4.scalars(select(Animals).filter_by(color="white")).all()
            assert len(whites) == 2
            count = session4.scalars(select(functions.count(1)).select_from(Animals)).all()
            assert count == [3]

        with session() as session5, session5.begin():
            session5.execute(delete(Animals).filter_by(color="white"))
            session5.delete(cat3)
            session5.execute(delete(Animals).filter_by(color="yellow"))

        with session() as session6:
            assert session6.scalars(select(functions.count(1)).select_from(Animals)).one() == 0
            with pytest.raises(SQLAlchemyError):
                session6.delete(cat2)
                session6.commit()
            session6.rollback()
    finally:
        with session() as cleanup_sess, cleanup_sess.begin():
            cleanup_sess.execute(delete(Animals))
        engine.close()
        assert engine.closed is True


def test_connect():
    engine = postgres.connect(
        postgres.Config(
            username="postgres",
            password="example",
            host="localhost",
            db="mock_pypepper",
            sslmode="disable",
        )
    )
    try:
        assert engine.closed is False
        assert postgres.ping(engine) is True
    finally:
        engine.close()
        assert engine.closed is True


if __name__ == "__main__":
    pytest.main()
