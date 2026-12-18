"""Əsas API axınları üçün smoke/integration testləri (SQLite üzərində)."""

import itertools
import uuid
from datetime import datetime, timedelta, timezone

from app.db import SessionLocal
from app import models as m

from conftest import TEST_ADMIN_PASSWORD, auth

_counter = itertools.count(1)


def uniq(prefix: str) -> str:
    return f"{prefix}{next(_counter)}-{uuid.uuid4().hex[:6]}"


def register_user(client, otp_codes, *, password="test-password-1"):
    """E-mail-siz qeydiyyat: token birbaşa gəlir, heç bir mail göndərilmir."""
    username = uniq("user")
    r = client.post(
        "/auth/register",
        json={
            "username": username,
            "password": password,
            "full_name": "Test User",
            "plate": "10-AA-100",
        },
    )
    assert r.status_code == 200, r.text
    assert otp_codes == []  # mail göndərilməməlidir
    return username, None, r.json()["token"]


def test_health(client):
    r = client.get("/health")
    assert r.status_code == 200
    assert r.json() == {"ok": True}


def test_stats_requires_auth(client):
    assert client.get("/stats").status_code == 401


def test_admin_login_wrong_and_right(client):
    assert client.post("/auth/login", json={"password": "səhv"}).status_code == 401
    r = client.post("/auth/login", json={"password": TEST_ADMIN_PASSWORD})
    assert r.status_code == 200
    assert r.json()["role"] == "admin"
    # "admin" adını yazmaq da əsas admin kimi işləməlidir
    r = client.post("/auth/login", json={"username": "admin", "password": TEST_ADMIN_PASSWORD})
    assert r.status_code == 200, r.text
    assert r.json()["role"] == "admin"


def test_short_password_rejected(client):
    r = client.post(
        "/auth/register",
        json={
            "username": uniq("shortpw"),
            "email": f"{uniq('s')}@example.com",
            "password": "abc123",  # 6 simvol — minimum 8-dir
            "plate": None,
        },
    )
    assert r.status_code == 422


def test_user_register_and_stats_privacy(client, otp_codes, admin_token):
    username, _email, token = register_user(client, otp_codes)
    assert token

    # İstifadəçi login + /auth/me
    r = client.post("/auth/user-login", json={"username": username, "password": "test-password-1"})
    assert r.status_code == 200, r.text
    user_token = r.json()["token"]
    r = client.get("/auth/me", headers=auth(user_token))
    assert r.status_code == 200 and r.json()["username"] == username

    # /stats istifadəçi üçün gəliri GİZLƏDİR, admin üçün AÇIQDIR.
    r = client.get("/stats", headers=auth(user_token))
    assert r.status_code == 200
    assert r.json()["revenue_today"] is None
    assert r.json()["arrivals_today"] is None

    r = client.get("/stats", headers=auth(admin_token))
    assert r.status_code == 200
    assert isinstance(r.json()["revenue_today"], (int, float))
    assert isinstance(r.json()["arrivals_today"], int)


def test_unverified_user_cannot_login(client):
    # Köhnə doğrulanmamış hesablar girişi edə bilmir (qeydiyyat artıq e-mail istəmir,
    # amma bu yoxlama köhnə hesablar üçün qalır).
    from app.security import hash_password

    username = uniq("unverified")
    with SessionLocal() as db:
        db.add(m.User(
            username=username, email=None, full_name="", plate=None,
            password_hash=hash_password("test-password-1"), is_verified=False,
        ))
        db.commit()
    r = client.post("/auth/user-login", json={"username": username, "password": "test-password-1"})
    assert r.status_code == 403
    assert r.json()["detail"]["code"] == "EMAIL_NOT_VERIFIED"


def test_spot_entry_exit_fee_subtracts_free_minutes(client, admin_token):
    # tariff: 1.0 ₼/saat, pulsuz 10 dəq (seed dəyəri)
    spot_no = uniq("T")
    r = client.post("/spots", json={"number": spot_no, "zone": "A", "is_active": True}, headers=auth(admin_token))
    assert r.status_code == 200, r.text
    spot_id = r.json()["id"]

    plate = "10-AA-777"
    r = client.post("/sessions/entry", json={"plate": plate, "spot_id": spot_id}, headers=auth(admin_token))
    assert r.status_code == 200, r.text

    # Eyni yerə ikinci maşın salınmaz.
    r = client.post("/sessions/entry", json={"plate": "10-AA-778", "spot_id": spot_id}, headers=auth(admin_token))
    assert r.status_code == 409

    # Giriş vaxtını 65 dəqiqə əvvələ çək: 65 - 10 pulsuz = 55 dəq => 1 saat = 1.0 ₼.
    # (Pulsuz dəqiqələr çıxılmasaydı ceil(65/60)=2 saat = 2.0 ₼ olardı.)
    with SessionLocal() as db:
        # Nömrə bazada tiresiz saxlanılır ("10AA777") — spot_id ilə axtar.
        row = db.query(m.ParkingSession).filter_by(spot_id=spot_id).one()
        row.entry_time = datetime.now(timezone.utc) - timedelta(minutes=65)
        db.commit()

    r = client.post("/sessions/exit", json={"plate": plate}, headers=auth(admin_token))
    assert r.status_code == 200, r.text
    assert float(r.json()["fee"]) == 1.0


def test_reservation_overlap_rejected(client, admin_token):
    spot_no = uniq("R")
    r = client.post("/spots", json={"number": spot_no, "zone": "B", "is_active": True}, headers=auth(admin_token))
    spot_id = r.json()["id"]

    start = datetime.now(timezone.utc) + timedelta(days=1)
    payload = {
        "plate": "10-BB-100",
        "spot_id": spot_id,
        "start_time": start.isoformat(),
        "end_time": (start + timedelta(hours=2)).isoformat(),
    }
    r = client.post("/reservations", json=payload, headers=auth(admin_token))
    assert r.status_code == 200, r.text

    # Üst-üstə düşən ikinci rezervasiya rədd edilir.
    overlap = dict(payload, plate="10-BB-200",
                   start_time=(start + timedelta(hours=1)).isoformat(),
                   end_time=(start + timedelta(hours=3)).isoformat())
    r = client.post("/reservations", json=overlap, headers=auth(admin_token))
    assert r.status_code == 409

    # İki saat sonra başlayan rezervasiya keçməlidir.
    later = dict(payload, plate="10-BB-300",
                 start_time=(start + timedelta(hours=2)).isoformat(),
                 end_time=(start + timedelta(hours=4)).isoformat())
    r = client.post("/reservations", json=later, headers=auth(admin_token))
    assert r.status_code == 200, r.text
