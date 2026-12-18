"""Yüngül, idempotent sxem təminatı (MVP mərhələsi üçün).

Cədvəllər yaradılır, PostgreSQL-də çatışmayan sütunlar/indekslər əlavə olunur.
Bu, Alembic-in əvəzi deyil: production-da sxem dəyişikliklərini idarə etmək
üçün Alembic-ə keçid planlaşdırılır (bax: README, "Production qeydləri").
"""

from sqlalchemy import text

_POSTGRES_STATEMENTS = [
    "ALTER TABLE reservation ADD COLUMN IF NOT EXISTS user_id INTEGER REFERENCES users(id)",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS email VARCHAR(120)",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS is_verified BOOLEAN NOT NULL DEFAULT TRUE",
    # E-mail üzrə unikal indeks — yalnız NULL olmayan e-maillər üçün (köhnə istifadəçilər).
    "CREATE UNIQUE INDEX IF NOT EXISTS ix_users_email ON users (email) WHERE email IS NOT NULL",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS is_active BOOLEAN NOT NULL DEFAULT TRUE",
]


def ensure_schema(engine, Base) -> None:
    Base.metadata.create_all(engine)
    if engine.dialect.name != "postgresql":
        return
    with engine.begin() as conn:
        for stmt in _POSTGRES_STATEMENTS:
            conn.execute(text(stmt))
