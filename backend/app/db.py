import os
from sqlalchemy import create_engine
from sqlalchemy.engine import URL
from sqlalchemy.orm import sessionmaker, declarative_base


def _database_url():
    """DATABASE_URL verilibsə ondan istifadə olunur (məs. testlərdə SQLite).

    Verilməyibsə köhnə davranış: DB_* dəyişənlərindən PostgreSQL URL-i qurulur.
    Qeyd: URL obyektinin str()-i parolu "***" ilə maskalayır, ona görə
    create_engine-ə obyektin özü verilməlidir (string yox).
    """
    url = os.getenv("DATABASE_URL", "").strip()
    if url:
        return url
    return URL.create(
        drivername="postgresql+psycopg2",
        username=os.environ["DB_USER"],
        password=os.environ["DB_PASSWORD"],
        host=os.environ["DB_HOST"],
        port=int(os.getenv("DB_PORT", "5432")),
        database=os.environ["DB_NAME"],
    )


_url = _database_url()
_connect_args = {"check_same_thread": False} if str(_url).startswith("sqlite") else {}

engine = create_engine(_url, pool_pre_ping=True, connect_args=_connect_args)
SessionLocal = sessionmaker(bind=engine, autoflush=False)
Base = declarative_base()


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
