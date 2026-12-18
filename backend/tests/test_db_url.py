"""Postgres URL-i qurularkən parolun itməməsi (regresiya testi).

Əvvəlki səhv: str(URL.create(...)) parolu "***" ilə maskalayırdı və
create_engine bu maskanı həqiqi parol kimi istifadə edirdi.
"""

from app.db import _database_url


def test_postgres_url_keeps_real_password(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("DB_USER", "parking")
    monkeypatch.setenv("DB_PASSWORD", "parking123")
    monkeypatch.setenv("DB_HOST", "db")
    monkeypatch.setenv("DB_PORT", "5432")
    monkeypatch.setenv("DB_NAME", "parking")

    url = _database_url()
    # Obyekt qayıdırsa, .password həqiqi paroldur; string qayıtsa render yoxla.
    password = getattr(url, "password", None)
    if password is None:
        password = url.render_as_string(hide_password=False)
        assert "parking123" in password
    else:
        assert password == "parking123"
