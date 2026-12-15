import os
from urllib.parse import quote_plus

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker, declarative_base
from dotenv import load_dotenv

load_dotenv()


def build_database_url(environ: dict | None = None) -> str:
    """Resolve the SQLAlchemy DSN from the environment.

    ``DATABASE_URL`` wins verbatim when set (compose and the test suite use
    this). Otherwise the DSN is assembled from the ``POSTGRES_*`` parts with
    the user and password percent-encoded, so characters like ``@``, ``:`` or
    ``/`` cannot corrupt the URL.

    There is deliberately no hardcoded credential fallback: without
    ``DATABASE_URL`` or ``POSTGRES_PASSWORD`` this fails loudly instead of
    silently connecting to a default local database.
    """
    env = os.environ if environ is None else environ

    url = env.get("DATABASE_URL")
    if url:
        return url

    password = env.get("POSTGRES_PASSWORD")
    if not password:
        raise RuntimeError(
            "DATABASE_URL is not set and POSTGRES_PASSWORD is missing: "
            "cannot build a database DSN."
        )

    user = quote_plus(env.get("POSTGRES_USER", "postgres"))
    host = env.get("POSTGRES_HOST", "localhost")
    port = env.get("POSTGRES_PORT", "5432")
    database = env.get("POSTGRES_DB", "agora")
    return f"postgresql://{user}:{quote_plus(password)}@{host}:{port}/{database}"


DATABASE_URL = build_database_url()

connect_args = {"check_same_thread": False} if DATABASE_URL.startswith("sqlite") else {}
engine = create_engine(DATABASE_URL, connect_args=connect_args)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

Base = declarative_base()


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
