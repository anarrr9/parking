"""Yeni funksiyalar: şifrə, çoxlu nömrə, abunəman, qara siyahı, hesabatlar,
ödənişlər, admin hesabları, gözləmə, uzatma və inteqrasiyalar."""

import itertools
import uuid
from datetime import datetime, timedelta, timezone

from app.db import SessionLocal
from app import models as m

from conftest import auth

_counter = itertools.count(1000)


def uniq(prefix: str) -> str:
    return f"{prefix}{next(_counter)}-{uuid.uuid4().hex[:6]}"


def register(client, plate="10-AA-100"):
    username = uniq("user")
    r = client.post("/auth/register", json={
        "username": username, "password": "test-password-1",
        "full_name": "Test", "plate": plate,
    })
    assert r.status_code == 200, r.text
    return username, r.json()["token"]


def make_spot(client, admin_token, zone="A"):
    r = client.post("/spots", json={"number": uniq("S"), "zone": zone, "is_active": True},
                    headers=auth(admin_token))
    assert r.status_code == 200, r.text
    return r.json()


def test_change_password_reset_and_deactivate(client, admin_token):
    username, token = register(client)
    me = client.get("/auth/me", headers=auth(token)).json()
    uid = me["id"]

    r = client.post("/auth/change-password",
                    json={"current_password": "səhvdir123", "new_password": "new-password-2"},
                    headers=auth(token))
    assert r.status_code == 401

    r = client.post("/auth/change-password",
                    json={"current_password": "test-password-1", "new_password": "new-password-2"},
                    headers=auth(token))
    assert r.status_code == 200
    assert client.post("/auth/user-login", json={"username": username, "password": "test-password-1"}).status_code == 401
    assert client.post("/auth/user-login", json={"username": username, "password": "new-password-2"}).status_code == 200

    # Admin reset
    r = client.put(f"/admin/users/{uid}/password", json={"new_password": "reset-password-3"},
                   headers=auth(admin_token))
    assert r.status_code == 200
    assert client.post("/auth/user-login", json={"username": username, "password": "reset-password-3"}).status_code == 200

    # Deaktivasiya girişi bağlayır
    r = client.put(f"/admin/users/{uid}/active", json={"is_active": False}, headers=auth(admin_token))
    assert r.status_code == 200 and r.json()["is_active"] is False
    r = client.post("/auth/user-login", json={"username": username, "password": "reset-password-3"})
    assert r.status_code == 403
    assert r.json()["detail"]["code"] == "ACCOUNT_DISABLED"

    r = client.put(f"/admin/users/{uid}/active", json={"is_active": True}, headers=auth(admin_token))
    assert r.status_code == 200
    assert client.post("/auth/user-login", json={"username": username, "password": "reset-password-3"}).status_code == 200


def test_multiple_plates_visible_in_my_sessions(client, otp_codes, admin_token):
    username, token = register(client, plate="10-AA-100")
    r = client.post("/auth/me/plates", json={"plate": "10-BB-200"}, headers=auth(token))
    assert r.status_code == 200, r.text
    assert "10BB200" in r.json()["plates"]

    spot = make_spot(client, admin_token)
    r = client.post("/sessions/entry", json={"plate": "10-BB-200", "spot_id": spot["id"]},
                    headers=auth(admin_token))
    assert r.status_code == 200, r.text

    sessions = client.get("/my/sessions", headers=auth(token)).json()
    assert any(s["plate"] == "10BB200" for s in sessions)

    r = client.post("/auth/me/plates/remove", json={"plate": "10-BB-200"}, headers=auth(token))
    assert r.status_code == 200
    assert "10BB200" not in r.json()["plates"]


def test_blacklist_blocks_entry_and_subscription_waives_fee(client, admin_token):
    spot = make_spot(client, admin_token)
    plate = "10-CC-300"
    r = client.post("/admin/blacklist", json={"plate": plate, "reason": "test"},
                    headers=auth(admin_token))
    assert r.status_code == 200, r.text
    blacklist_id = r.json()["id"]

    r = client.post("/sessions/entry", json={"plate": plate, "spot_id": spot["id"]},
                    headers=auth(admin_token))
    assert r.status_code == 403

    r = client.delete(f"/admin/blacklist/{blacklist_id}", headers=auth(admin_token))
    assert r.status_code == 200

    # Abunəman: 3 saatlıq qalma pulsuzdur
    plate2 = "10-DD-400"
    r = client.post("/admin/subscriptions", json={"plate": plate2, "days": 30, "price": 50},
                    headers=auth(admin_token))
    assert r.status_code == 200, r.text

    r = client.post("/sessions/entry", json={"plate": plate2, "spot_id": spot["id"]},
                    headers=auth(admin_token))
    assert r.status_code == 200, r.text
    with SessionLocal() as db:
        row = db.query(m.ParkingSession).filter_by(spot_id=spot["id"]).order_by(m.ParkingSession.id.desc()).first()
        row.entry_time = datetime.now(timezone.utc) - timedelta(hours=3)
        db.commit()
    r = client.post("/sessions/exit", json={"plate": plate2}, headers=auth(admin_token))
    assert r.status_code == 200, r.text
    assert float(r.json()["fee"]) == 0.0


def test_reservation_extend_waitlist_reports_overstay_audit(client, otp_codes, admin_token):
    spot = make_spot(client, admin_token)
    start = datetime.now(timezone.utc) + timedelta(days=2)
    r = client.post("/reservations", json={
        "plate": "10-EE-500", "spot_id": spot["id"],
        "start_time": start.isoformat(), "end_time": (start + timedelta(hours=2)).isoformat(),
    }, headers=auth(admin_token))
    assert r.status_code == 200, r.text
    rid = r.json()["id"]

    # Uzadıqdan sonra ikinci rezervasiya ilə toqquşma olsaydı rədd edilərdi;
    # boş vaxta uzatma keçməlidir.
    r = client.put(f"/reservations/{rid}/extend",
                   json={"end_time": (start + timedelta(hours=5)).isoformat()},
                   headers=auth(admin_token))
    assert r.status_code == 200, r.text

    # Gözləmə siyahısı: maşın çıxanda qeyd notified olmalıdır
    username, token = register(client, plate="10-FF-600")
    r = client.post("/waitlist", json={"plate": "10-FF-600"}, headers=auth(token))
    assert r.status_code == 200, r.text

    spot2 = make_spot(client, admin_token)
    client.post("/sessions/entry", json={"plate": "10-GG-700", "spot_id": spot2["id"]},
                headers=auth(admin_token))
    r = client.post("/sessions/exit", json={"plate": "10-GG-700"}, headers=auth(admin_token))
    assert r.status_code == 200, r.text

    waiting = client.get("/waitlist", headers=auth(admin_token)).json()
    mine = [w for w in waiting if w["plate"] == "10FF600"]
    assert mine and mine[0]["notified_at"] is not None

    # Hesabatlar
    r = client.get("/admin/reports?days=7", headers=auth(admin_token))
    assert r.status_code == 200, r.text
    body = r.json()
    assert len(body["daily"]) == 7
    assert len(body["hourly_arrivals_7d"]) == 24
    assert isinstance(body["revenue_total"], (int, float))

    r = client.get("/admin/reports/export.csv", headers=auth(admin_token))
    assert r.status_code == 200
    assert "text/csv" in r.headers["content-type"]
    assert "10FF600" not in r.text  # gözləyən sessiya deyil; sadəcə başlıq yoxlaması
    assert "plate" in r.text

    # Gecikmə (48 saat içəridə)
    spot3 = make_spot(client, admin_token)
    client.post("/sessions/entry", json={"plate": "10-HH-800", "spot_id": spot3["id"]},
                headers=auth(admin_token))
    with SessionLocal() as db:
        row = db.query(m.ParkingSession).filter_by(spot_id=spot3["id"]).one()
        row.entry_time = datetime.now(timezone.utc) - timedelta(hours=48)
        db.commit()
    over = client.get("/admin/overstay?hours=24", headers=auth(admin_token)).json()
    assert any(o["plate"] == "10HH800" for o in over)

    # Audit loqu
    audit = client.get("/admin/audit?limit=50", headers=auth(admin_token)).json()
    assert any(a["action"] == "spot_created" for a in audit)


def test_admin_accounts_payments_and_integrations(client, otp_codes, admin_token, monkeypatch):
    # Çoxlu admin hesabı
    uname = uniq("boss")
    r = client.post("/admin/accounts", json={"username": uname, "password": "boss-password-1"},
                    headers=auth(admin_token))
    assert r.status_code == 200, r.text
    new_admin_id = r.json()["id"]

    r = client.post("/auth/login", json={"username": uname, "password": "boss-password-1"})
    assert r.status_code == 200, r.text
    boss_token = r.json()["token"]
    me = client.get("/auth/me", headers=auth(boss_token)).json()
    assert me["username"] == uname

    # Ödəniş qeydi + istifadəçinin öz ödənişləri
    username, token = register(client)
    me = client.get("/auth/me", headers=auth(token)).json()
    spot = make_spot(client, admin_token)
    entry = client.post("/sessions/entry", json={"plate": "10-II-900", "spot_id": spot["id"]},
                        headers=auth(admin_token)).json()
    r = client.post("/admin/payments", json={
        "session_id": entry["id"], "user_id": me["id"], "amount": 2.5, "method": "card",
    }, headers=auth(admin_token))
    assert r.status_code == 200, r.text
    my_payments = client.get("/my/payments", headers=auth(token)).json()
    assert any(p["amount"] == 2.5 for p in my_payments)

    # İnteqrasiya sirri kameralar/şlaqbaum üçün
    monkeypatch.setenv("INTEGRATION_SECRET", "test-integration-secret")
    plate = "10-JJ-111"
    int_spot = make_spot(client, admin_token)
    r = client.post("/integrations/barrier", json={"plate": plate, "spot_id": int_spot["id"], "action": "entry"})
    assert r.status_code == 401
    r = client.post("/integrations/barrier",
                    json={"plate": plate, "spot_id": int_spot["id"], "action": "entry"},
                    headers={"X-Integration-Secret": "test-integration-secret"})
    assert r.status_code == 200, r.text
    assert r.json()["barrier"] == "open"
    assert r.json()["ticket"].startswith("SES-")

    r = client.post("/integrations/camera/recognize", json={"plate": plate},
                    headers={"X-Integration-Secret": "test-integration-secret"})
    assert r.status_code == 200, r.text
    assert r.json()["inside"] is True
    assert r.json()["blacklisted"] is False

    # QR ticket lookup
    ticket = client.post("/integrations/barrier", json={"plate": plate, "action": "exit"},
                         headers={"X-Integration-Secret": "test-integration-secret"})
    assert ticket.status_code == 200, ticket.text

    # Admin hesabını sil (env admin)
    r = client.delete(f"/admin/accounts/{new_admin_id}", headers=auth(admin_token))
    assert r.status_code == 200, r.text
    r = client.post("/auth/login", json={"username": uname, "password": "boss-password-1"})
    assert r.status_code == 401
