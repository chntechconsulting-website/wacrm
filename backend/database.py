import os
from sqlalchemy import create_engine
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy.orm import sessionmaker
from config import settings


def _positive_int_env(name: str, default: int) -> int:
    try:
        value = int(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default
    return value if value > 0 else default


# SQLAlchemy's QueuePool defaults (5 + 10 overflow, 30s checkout wait) are too
# small for concurrent media/API traffic and make exhaustion stall requests.
# Env-overridable so production capacity can be tuned without a code change.
DB_POOL_SIZE = _positive_int_env("DB_POOL_SIZE", 10)
DB_MAX_OVERFLOW = _positive_int_env("DB_MAX_OVERFLOW", 20)
DB_POOL_TIMEOUT = _positive_int_env("DB_POOL_TIMEOUT", 10)
DB_POOL_RECYCLE = _positive_int_env("DB_POOL_RECYCLE", 1800)

# Create engine for MySQL
try:
    engine = create_engine(
        settings.DATABASE_URL,
        pool_pre_ping=True,
        pool_recycle=DB_POOL_RECYCLE,
        pool_size=DB_POOL_SIZE,
        max_overflow=DB_MAX_OVERFLOW,
        pool_timeout=DB_POOL_TIMEOUT,
        pool_use_lifo=True,
        echo=False
    )
except Exception as e:
    print(f"Warning: Failed to connect to MySQL database URL {settings.DATABASE_URL}: {e}")
    # Fallback to sqlite for testing if MySQL URL fails initialization
    fallback_url = "sqlite:///./wa_crm_fallback.db"
    print(f"Using fallback database: {fallback_url}")
    engine = create_engine(fallback_url, connect_args={"check_same_thread": False})

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

Base = declarative_base()

# Register tenant filtering/stamping on every Session, including sessions
# created directly by tests, scripts and background jobs.
from services.tenant_scoping import install_tenant_scoping  # noqa: E402

install_tenant_scoping()

def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
