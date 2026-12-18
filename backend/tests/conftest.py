"""Test mühiti: real Postgres əvəzinə müvəqqəti SQLite faylı istifadə olunur.

Ətraf dəyişənləri app import olunmazdan ƏVVƏL qurulmalıdır, çünki
db.py / security.py onları import zamanı oxuyur.
"""

import os
import sys
import tempfile
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_DIR))

_tmpdir = tempfile.mkdtemp(prefix="parking-tests-")
os.environ["DATABASE_URL"] = f"sqlite:///{Path(_tmpdir, 'test.db').as_posix()}"
os.environ["SECRET_KEY"] = "test-secret-key-for-pytest-only"
os.environ["ADMIN_PASSWORD"] = "test-admin-123"
for _k in ("SMTP_HOST", "SMTP_USER", "SMTP_PASSWORD", "SMTP_FROM"):
    os.environ[_k] = ""

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import app.main as main_module  # noqa: E402

TEST_ADMIN_PASSWORD = "test-admin-123"


@pytest.fixture()
def otp_codes():
    """Saxta mailer-in tutduğu OTP kodları: [(email, kod, username), ...]."""
    return []


@pytest.fixture()
def client(otp_codes, monkeypatch):
    def fake_send(to_email, code, username):
        otp_codes.append((to_email, code, username))
        return True

    # issue_and_send_otp main modulundakı adı çağırır — onu əvəz edirik.
    monkeypatch.setattr(main_module, "send_verification_email", fake_send)
    with TestClient(main_module.app) as c:
        yield c


@pytest.fixture()
def admin_token(client):
    r = client.post("/auth/login", json={"password": TEST_ADMIN_PASSWORD})
    assert r.status_code == 200, r.text
    return r.json()["token"]


def auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}
