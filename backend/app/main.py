import csv
import hmac
import io
import math
import os
import re
import time
import logging
from datetime import datetime, timedelta, timezone
from contextlib import asynccontextmanager
from fastapi import FastAPI, Depends, Header, HTTPException, Query, Response
from sqlalchemy import select, func, text, or_
from sqlalchemy.orm import Session
from sqlalchemy.exc import OperationalError

from . import models as m, schemas as s
from .db import engine, get_db, Base, SessionLocal
from .migrations import ensure_schema
from .mailer import send_verification_email
from .telegram import send_telegram
from .security import (
    check_password,
    hash_password,
    verify_password,
    generate_otp,
    hash_otp,
    verify_otp,
    create_token,
    require_auth,
    require_admin,
)

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("parking")

BAKU_TZ = timezone(timedelta(hours=4))
OTP_EXPIRE_MINUTES = 10
OTP_MAX_ATTEMPTS = 5
OTP_RESEND_COOLDOWN_SEC = 60


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def as_utc(dt: datetime) -> datetime:
    """Naive datetime-i UTC hesab et (SQLite testləri üçün; Postgres aware qaytarır)."""
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def norm(plate: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", plate.upper())


def clean_plate(plate: str) -> str:
    cleaned = norm(plate)
    if len(cleaned) < 3:
        raise HTTPException(422, "Nömrə ən azı 3 hərf və ya rəqəmdən ibarət olmalıdır")
    return cleaned


def clean_username(username: str) -> str:
    u = username.strip().lower()
    if not re.fullmatch(r"[a-z0-9_.-]{3,40}", u):
        raise HTTPException(
            422,
            "İstifadəçi adı 3-40 simvol olmalı və yalnız latın hərfi, rəqəm, . _ - ehtiva etməlidir",
        )
    if u == "admin":
        raise HTTPException(409, "Bu istifadəçi adı istifadə oluna bilməz")
    return u


def clean_email(email: str) -> str:
    em = email.strip().lower()
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", em) or len(em) > 120:
        raise HTTPException(422, "Düzgün e-mail ünvanı daxil edin")
    return em


def actor_name(payload: dict) -> str:
    return str(payload.get("sub") or "user")


def record_audit(db: Session, payload: dict, action: str, details: str = "") -> None:
    try:
        db.add(m.AuditLog(actor=actor_name(payload), action=action, details=details[:500]))
        db.commit()
    except Exception:
        db.rollback()


def ensure_user_plate(db: Session, u: m.User, plate: str | None) -> None:
    if not plate:
        return
    exists = db.scalar(
        select(m.UserPlate).where(m.UserPlate.user_id == u.id, m.UserPlate.plate == plate)
    )
    if not exists:
        db.add(m.UserPlate(user_id=u.id, plate=plate))


def get_user_plates(db: Session, u: m.User) -> list[str]:
    plates = set()
    if u.plate:
        plates.add(u.plate)
    plates.update(
        db.scalars(select(m.UserPlate.plate).where(m.UserPlate.user_id == u.id)).all()
    )
    return sorted(plates)


def is_blacklisted(db: Session, plate: str) -> bool:
    return bool(db.scalar(select(m.Blacklist).where(m.Blacklist.plate == plate)))


def has_active_subscription(db: Session, plate: str, at: datetime | None = None) -> bool:
    at = at or utcnow()
    sub = db.scalar(
        select(m.Subscription).where(
            m.Subscription.plate == plate,
            m.Subscription.is_active.is_(True),
            m.Subscription.start_time <= at,
            m.Subscription.end_time >= at,
        )
    )
    return sub is not None


def ticket_code(kind: str, obj_id: int, plate: str) -> str:
    return f"{kind}-{obj_id}-{plate}"


def issue_and_send_otp(u: m.User, db: Session) -> bool:
    code = generate_otp()
    now = utcnow()
    rec = db.scalar(select(m.EmailVerification).where(m.EmailVerification.user_id == u.id))
    if rec:
        rec.code_hash = hash_otp(u.id, code)
        rec.expires_at = now + timedelta(minutes=OTP_EXPIRE_MINUTES)
        rec.attempts = 0
        rec.sent_at = now
    else:
        db.add(
            m.EmailVerification(
                user_id=u.id,
                code_hash=hash_otp(u.id, code),
                expires_at=now + timedelta(minutes=OTP_EXPIRE_MINUTES),
                attempts=0,
                sent_at=now,
            )
        )
    db.commit()

    try:
        return send_verification_email(u.email, code, u.username)
    except Exception:
        log.exception("E-mail göndərilərkən xəta baş verdi")
        raise HTTPException(
            502,
            "Doğrulama e-maili göndərilə bilmədi. Serverin SMTP ayarlarını yoxlayın.",
        )


@asynccontextmanager
async def lifespan(app: FastAPI):
    ready = False
    for _ in range(30):
        try:
            ensure_schema(engine, Base)
            ready = True
            break
        except OperationalError:
            time.sleep(2)
    if ready:
        with SessionLocal() as db:
            if not db.get(m.Tariff, 1):
                db.add(m.Tariff(id=1, price_per_hour=1.0, free_minutes=10))
                db.commit()
    else:
        log.error("Baza 60 saniyə ərzində əlçatan olmadı; tarif seed edilmədi")
    yield


app = FastAPI(title="Parking API", lifespan=lifespan)


@app.get("/health")
def health(db: Session = Depends(get_db)):
    db.execute(text("SELECT 1"))
    return {"ok": True}


# ---------- Auth ----------

@app.post("/auth/login")
def admin_login(data: s.Login, db: Session = Depends(get_db)):
    uname = (data.username or "").strip().lower()
    if uname:
        account = db.scalar(select(m.AdminAccount).where(m.AdminAccount.username == uname))
        if account and account.is_active and verify_password(data.password, account.password_hash):
            return {
                "token": create_token(account.username, "admin", admin_id=account.id),
                "role": "admin",
                "username": account.username,
            }
        # "admin" adı əsas (env) admin deməkdir — köhnə giriş yolu da işləməlidir.
        if uname != "admin":
            raise HTTPException(401, "Admin adı və ya şifrə səhvdir")
    if not check_password(data.password):
        raise HTTPException(401, "Admin şifrəsi səhvdir")
    return {"token": create_token("admin", "admin"), "role": "admin"}


@app.post("/auth/register")
def user_register(data: s.UserRegister, db: Session = Depends(get_db)):
    # Qeydiyyat e-mail/Gmail tələb etmir: hesab dərhal təsdiqlənir və token qaytarılır.
    # E-mail sahəsi köhnə müştərilərlə uyğunluq üçün optional saxlanılır.
    uname = clean_username(data.username)
    email = clean_email(data.email) if data.email and data.email.strip() else None
    plate = clean_plate(data.plate) if data.plate and data.plate.strip() else None

    by_user = db.scalar(select(m.User).where(m.User.username == uname))
    by_email = (
        db.scalar(select(m.User).where(m.User.email == email)) if email else None
    )

    if by_user and by_user.is_verified:
        raise HTTPException(409, "Bu istifadəçi adı artıq qeydiyyatdadır")
    if by_email and by_email.is_verified:
        raise HTTPException(409, "Bu e-mail ünvanı artıq qeydiyyatdadır")

    if by_user and by_email and by_user.id != by_email.id:
        db.delete(by_user)
        db.flush()
        u = by_email
    else:
        u = by_email or by_user

    if u:
        u.username = uname
        u.email = email
        u.full_name = (data.full_name or "").strip()
        u.plate = plate
        u.password_hash = hash_password(data.password)
        u.is_verified = True
        ensure_user_plate(db, u, plate)
        db.commit()
        db.refresh(u)
    else:
        u = m.User(
            username=uname,
            email=email,
            full_name=(data.full_name or "").strip(),
            plate=plate,
            password_hash=hash_password(data.password),
            is_verified=True,
        )
        db.add(u)
        db.flush()
        ensure_user_plate(db, u, plate)
        db.commit()
        db.refresh(u)

    return {
        "token": create_token(u.username, "user", u.id),
        "role": "user",
        "user": s.UserOut.model_validate(u).model_dump(),
    }


@app.post("/auth/verify-email")
def verify_email(data: s.VerifyEmailIn, db: Session = Depends(get_db)):
    email = clean_email(data.email)
    code = data.code.strip()
    if not code.isdigit() or len(code) != 6:
        raise HTTPException(422, "Kod 6 rəqəmdən ibarət olmalıdır")

    u = db.scalar(select(m.User).where(m.User.email == email))
    if not u:
        raise HTTPException(404, "Bu e-mail ünvanı ilə hesab tapılmadı")
    if u.is_verified:
        return {
            "token": create_token(u.username, "user", u.id),
            "role": "user",
            "user": s.UserOut.model_validate(u).model_dump(),
        }

    rec = db.scalar(select(m.EmailVerification).where(m.EmailVerification.user_id == u.id))
    if not rec:
        raise HTTPException(400, "Aktiv doğrulama kodu yoxdur. Yenidən kod istəyin.")

    now = utcnow()
    if as_utc(rec.expires_at) < now:
        db.delete(rec)
        db.commit()
        raise HTTPException(400, "Doğrulama kodunun vaxtı bitib. Yeni kod istəyin.")

    if rec.attempts >= OTP_MAX_ATTEMPTS:
        db.delete(rec)
        db.commit()
        raise HTTPException(429, "Çox sayda səhv cəhd. Yeni doğrulama kodu istəyin.")

    if not verify_otp(u.id, code, rec.code_hash):
        rec.attempts += 1
        left = OTP_MAX_ATTEMPTS - rec.attempts
        db.commit()
        if left <= 0:
            raise HTTPException(429, "Kod ləğv edildi. Yeni doğrulama kodu istəyin.")
        raise HTTPException(400, f"Doğrulama kodu yanlışdır. Qalan cəhd: {left}")

    u.is_verified = True
    db.delete(rec)
    db.commit()
    db.refresh(u)
    return {
        "token": create_token(u.username, "user", u.id),
        "role": "user",
        "user": s.UserOut.model_validate(u).model_dump(),
    }


@app.post("/auth/resend-code")
def resend_code(data: s.ResendCodeIn, db: Session = Depends(get_db)):
    email = clean_email(data.email)
    u = db.scalar(select(m.User).where(m.User.email == email))
    if not u:
        raise HTTPException(404, "Bu e-mail ünvanı ilə hesab tapılmadı")
    if u.is_verified:
        raise HTTPException(400, "Bu hesab artıq təsdiqlənib, daxil ola bilərsiniz.")

    rec = db.scalar(select(m.EmailVerification).where(m.EmailVerification.user_id == u.id))
    if rec:
        elapsed = (utcnow() - as_utc(rec.sent_at)).total_seconds()
        if elapsed < OTP_RESEND_COOLDOWN_SEC:
            wait = math.ceil(OTP_RESEND_COOLDOWN_SEC - elapsed)
            raise HTTPException(429, f"Yeni kod üçün {wait} saniyə gözləyin.")

    sent_real = issue_and_send_otp(u, db)
    return {"ok": True, "email": u.email, "dev_mode": not sent_real}


@app.post("/auth/user-login")
def user_login(data: s.UserLogin, db: Session = Depends(get_db)):
    ident = data.username.strip().lower()
    u = db.scalar(
        select(m.User).where(or_(m.User.username == ident, m.User.email == ident))
    )
    if not u or not verify_password(data.password, u.password_hash):
        raise HTTPException(401, "İstifadəçi adı, e-mail və ya şifrə səhvdir")
    if not u.is_active:
        raise HTTPException(
            403,
            {
                "code": "ACCOUNT_DISABLED",
                "message": "Hesabınız admin tərəfindən deaktiv edilib.",
            },
        )
    if not u.is_verified:
        raise HTTPException(
            403,
            {
                "code": "EMAIL_NOT_VERIFIED",
                "message": "E-mail ünvanınız hələ təsdiqlənməyib.",
                "email": u.email,
            },
        )
    return {
        "token": create_token(u.username, "user", u.id),
        "role": "user",
        "user": s.UserOut.model_validate(u).model_dump(),
    }


@app.get("/auth/me")
def get_me(payload: dict = Depends(require_auth), db: Session = Depends(get_db)):
    if payload.get("role") == "admin":
        if payload.get("aid"):
            account = db.get(m.AdminAccount, payload.get("aid"))
            if not account or not account.is_active:
                raise HTTPException(401, "Admin hesabı tapılmadı")
            return {"role": "admin", "username": account.username}
        return {"role": "admin", "username": "admin"}
    u = db.get(m.User, payload.get("uid"))
    if not u:
        raise HTTPException(401, "İstifadəçi tapılmadı")
    return {
        "role": "user",
        "id": u.id,
        "username": u.username,
        "email": u.email,
        "full_name": u.full_name,
        "plate": u.plate,
        "plates": get_user_plates(db, u),
        "is_active": u.is_active,
    }


@app.put("/auth/me")
def update_me(
    data: s.UserUpdate,
    payload: dict = Depends(require_auth),
    db: Session = Depends(get_db),
):
    if payload.get("role") != "user":
        raise HTTPException(400, "Yalnız istifadəçi profili yenilənə bilər")
    u = db.get(m.User, payload.get("uid"))
    if not u:
        raise HTTPException(401, "İstifadəçi tapılmadı")
    u.full_name = (data.full_name or "").strip()
    u.plate = clean_plate(data.plate) if data.plate and data.plate.strip() else None
    ensure_user_plate(db, u, u.plate)
    db.commit()
    db.refresh(u)
    return {
        "role": "user",
        "id": u.id,
        "username": u.username,
        "email": u.email,
        "full_name": u.full_name,
        "plate": u.plate,
        "plates": get_user_plates(db, u),
        "is_active": u.is_active,
    }


@app.post("/auth/change-password")
def change_password(
    data: s.ChangePasswordIn,
    payload: dict = Depends(require_auth),
    db: Session = Depends(get_db),
):
    if payload.get("role") != "user":
        raise HTTPException(400, "Şifrə yalnız istifadəçi tərəfindən dəyişilə bilər")
    u = db.get(m.User, payload.get("uid"))
    if not u:
        raise HTTPException(401, "İstifadəçi tapılmadı")
    if not verify_password(data.current_password, u.password_hash):
        raise HTTPException(401, "Cari şifrə səhvdir")
    u.password_hash = hash_password(data.new_password)
    db.commit()
    record_audit(db, payload, "change_password", u.username)
    return {"ok": True}


def _require_user(payload: dict, db: Session) -> m.User:
    if payload.get("role") != "user":
        raise HTTPException(400, "Yalnız istifadəçi nömrə idarə edə bilər")
    u = db.get(m.User, payload.get("uid"))
    if not u:
        raise HTTPException(401, "İstifadəçi tapılmadı")
    return u


@app.get("/auth/me/plates")
def my_plates(payload: dict = Depends(require_auth), db: Session = Depends(get_db)):
    u = _require_user(payload, db)
    return {"plates": get_user_plates(db, u)}


@app.post("/auth/me/plates")
def add_my_plate(
    data: s.PlateIn,
    payload: dict = Depends(require_auth),
    db: Session = Depends(get_db),
):
    u = _require_user(payload, db)
    plate = clean_plate(data.plate)
    ensure_user_plate(db, u, plate)
    db.commit()
    return {"plates": get_user_plates(db, u)}


@app.post("/auth/me/plates/remove")
def remove_my_plate(
    data: s.PlateIn,
    payload: dict = Depends(require_auth),
    db: Session = Depends(get_db),
):
    u = _require_user(payload, db)
    plate = clean_plate(data.plate)
    row = db.scalar(
        select(m.UserPlate).where(m.UserPlate.user_id == u.id, m.UserPlate.plate == plate)
    )
    if row:
        db.delete(row)
        db.commit()
    if u.plate == plate:
        u.plate = None
        db.commit()
    return {"plates": get_user_plates(db, u)}


def _admin_user_out(u: m.User) -> dict:
    return {
        "id": u.id,
        "username": u.username,
        "email": u.email,
        "full_name": u.full_name,
        "plate": u.plate,
        "is_verified": u.is_verified,
        "is_active": u.is_active,
        "created_at": u.created_at,
    }


@app.get("/admin/users")
def list_users(payload: dict = Depends(require_admin), db: Session = Depends(get_db)):
    users = db.scalars(select(m.User).order_by(m.User.id.desc()).limit(500)).all()
    return [_admin_user_out(u) for u in users]


@app.put("/admin/users/{user_id}/password")
def admin_reset_user_password(
    user_id: int,
    data: s.AdminResetPasswordIn,
    payload: dict = Depends(require_admin),
    db: Session = Depends(get_db),
):
    u = db.get(m.User, user_id)
    if not u:
        raise HTTPException(404, "İstifadəçi tapılmadı")
    u.password_hash = hash_password(data.new_password)
    u.is_active = True
    db.commit()
    record_audit(db, payload, "user_password_reset", u.username)
    return {"ok": True}


@app.put("/admin/users/{user_id}/active")
def admin_set_user_active(
    user_id: int,
    data: s.UserActiveIn,
    payload: dict = Depends(require_admin),
    db: Session = Depends(get_db),
):
    u = db.get(m.User, user_id)
    if not u:
        raise HTTPException(404, "İstifadəçi tapılmadı")
    u.is_active = data.is_active
    db.commit()
    record_audit(db, payload, "user_active_set", f"{u.username}={data.is_active}")
    return _admin_user_out(u)


def _clean_admin_username(username: str) -> str:
    u = username.strip().lower()
    if not re.fullmatch(r"[a-z0-9_.-]{3,40}", u):
        raise HTTPException(422, "Admin adı 3-40 simvol olmalı, yalnız latın hərfi, rəqəm, . _ - ehtiva etməlidir")
    return u


@app.get("/admin/accounts")
def list_admin_accounts(payload: dict = Depends(require_admin), db: Session = Depends(get_db)):
    accounts = db.scalars(select(m.AdminAccount).order_by(m.AdminAccount.id)).all()
    return [
        {"id": a.id, "username": a.username, "is_active": a.is_active, "created_at": a.created_at}
        for a in accounts
    ]


@app.post("/admin/accounts")
def create_admin_account(
    data: s.AdminAccountIn,
    payload: dict = Depends(require_admin),
    db: Session = Depends(get_db),
):
    uname = _clean_admin_username(data.username)
    if db.scalar(select(m.AdminAccount).where(m.AdminAccount.username == uname)):
        raise HTTPException(409, "Bu admin adı artıq var")
    account = m.AdminAccount(username=uname, password_hash=hash_password(data.password))
    db.add(account)
    db.commit()
    db.refresh(account)
    record_audit(db, payload, "admin_account_created", uname)
    return {"id": account.id, "username": account.username, "is_active": account.is_active}


@app.delete("/admin/accounts/{account_id}")
def delete_admin_account(
    account_id: int,
    payload: dict = Depends(require_admin),
    db: Session = Depends(get_db),
):
    if payload.get("aid") == account_id:
        raise HTTPException(400, "Öz hesabını silə bilməzsən")
    account = db.get(m.AdminAccount, account_id)
    if not account:
        raise HTTPException(404, "Admin hesabı tapılmadı")
    # Qeyd: env əsas admin (ADMIN_PASSWORD) həmişə qalır, ona görə son DB
    # hesabını silmək sistemi kilidləmir.
    db.delete(account)
    db.commit()
    record_audit(db, payload, "admin_account_deleted", str(account_id))
    return {"deleted": account_id}


# ---------- Spots ----------

def spot_status_map(db: Session):
    now = utcnow()
    busy = set(
        db.scalars(
            select(m.ParkingSession.spot_id).where(m.ParkingSession.exit_time.is_(None))
        )
    )
    resv = set(
        db.scalars(
            select(m.Reservation.spot_id).where(
                m.Reservation.start_time <= now,
                m.Reservation.end_time >= now,
            )
        )
    )
    return busy, resv


def calc_spot_status(sp: m.Spot, busy: set[int], resv: set[int]) -> str:
    if not sp.is_active:
        return "disabled"
    if sp.id in busy:
        return "occupied"
    if sp.id in resv:
        return "reserved"
    return "free"


@app.get("/spots", response_model=list[s.SpotOut])
def list_spots(db: Session = Depends(get_db)):
    busy, resv = spot_status_map(db)
    out = []
    for sp in db.scalars(select(m.Spot).order_by(m.Spot.zone, m.Spot.number)):
        st = calc_spot_status(sp, busy, resv)
        out.append(
            s.SpotOut(
                id=sp.id,
                number=sp.number,
                zone=sp.zone,
                is_active=sp.is_active,
                status=st,
            )
        )
    return out


@app.post("/spots", response_model=s.SpotOut)
def create_spot(data: s.SpotIn, payload: dict = Depends(require_admin), db: Session = Depends(get_db)):
    number = data.number.strip()
    zone = data.zone.strip() or "A"
    if not number:
        raise HTTPException(422, "Yerin nömrəsi boş ola bilməz")
    if db.scalar(select(m.Spot).where(m.Spot.number == number)):
        raise HTTPException(409, "Bu nömrəli yer artıq var")
    sp = m.Spot(number=number, zone=zone, is_active=data.is_active)
    db.add(sp)
    db.commit()
    db.refresh(sp)
    record_audit(db, payload, "spot_created", f"{sp.number} zona {sp.zone}")
    st = "free" if sp.is_active else "disabled"
    return s.SpotOut(
        id=sp.id, number=sp.number, zone=sp.zone, is_active=sp.is_active, status=st
    )


@app.put("/spots/{spot_id}", response_model=s.SpotOut)
def update_spot(spot_id: int, data: s.SpotIn, payload: dict = Depends(require_admin), db: Session = Depends(get_db)):
    sp = db.get(m.Spot, spot_id)
    if not sp:
        raise HTTPException(404, "Yer tapılmadı")

    number = data.number.strip()
    zone = data.zone.strip() or "A"
    if not number:
        raise HTTPException(422, "Yerin nömrəsi boş ola bilməz")

    duplicate = db.scalar(
        select(m.Spot).where(m.Spot.number == number, m.Spot.id != spot_id)
    )
    if duplicate:
        raise HTTPException(409, "Bu nömrəli başqa yer artıq var")

    busy, resv = spot_status_map(db)
    if not data.is_active and spot_id in busy:
        raise HTTPException(409, "İçəridə maşın olan yeri deaktiv etmək olmaz")

    sp.number = number
    sp.zone = zone
    sp.is_active = data.is_active
    db.commit()
    db.refresh(sp)
    record_audit(db, payload, "spot_updated", f"{sp.number} zona {sp.zone} aktiv={sp.is_active}")

    st = calc_spot_status(sp, busy, resv)
    return s.SpotOut(
        id=sp.id, number=sp.number, zone=sp.zone, is_active=sp.is_active, status=st
    )


@app.delete("/spots/{spot_id}")
def delete_spot(spot_id: int, payload: dict = Depends(require_admin), db: Session = Depends(get_db)):
    sp = db.get(m.Spot, spot_id)
    if not sp:
        raise HTTPException(404, "Yer tapılmadı")
    used = db.scalar(
        select(func.count())
        .select_from(m.ParkingSession)
        .where(m.ParkingSession.spot_id == spot_id)
    )
    booked = db.scalar(
        select(func.count())
        .select_from(m.Reservation)
        .where(m.Reservation.spot_id == spot_id)
    )
    if used or booked:
        raise HTTPException(409, "Tarixçəsi olan yeri silmək olmaz, onu deaktiv edin")
    db.delete(sp)
    db.commit()
    record_audit(db, payload, "spot_deleted", str(spot_id))
    return {"deleted": spot_id}


# ---------- Sessions ----------

def to_out(row: m.ParkingSession, spot_number: str | None) -> s.SessionOut:
    return s.SessionOut(
        id=row.id,
        plate=row.plate,
        spot_id=row.spot_id,
        spot_number=spot_number,
        entry_time=row.entry_time,
        exit_time=row.exit_time,
        fee=float(row.fee) if row.fee is not None else None,
    )


def perform_entry(db: Session, plate_raw: str, spot_id: int) -> tuple[m.ParkingSession, m.Spot]:
    plate = clean_plate(plate_raw)
    if is_blacklisted(db, plate):
        raise HTTPException(403, "Bu nömrə qara siyahıdadır, giriş qadağandır")
    sp = db.get(m.Spot, spot_id)
    if not sp or not sp.is_active:
        raise HTTPException(404, "Yer tapılmadı və ya deaktivdir")
    if db.scalar(
        select(m.ParkingSession).where(
            m.ParkingSession.plate == plate,
            m.ParkingSession.exit_time.is_(None),
        )
    ):
        raise HTTPException(409, "Bu maşın artıq içəridədir")
    if db.scalar(
        select(m.ParkingSession).where(
            m.ParkingSession.spot_id == sp.id,
            m.ParkingSession.exit_time.is_(None),
        )
    ):
        raise HTTPException(409, "Bu yer doludur")
    now = utcnow()
    other = db.scalar(
        select(m.Reservation).where(
            m.Reservation.spot_id == sp.id,
            m.Reservation.start_time <= now,
            m.Reservation.end_time >= now,
            m.Reservation.plate != plate,
        )
    )
    if other:
        raise HTTPException(409, "Bu yer başqa maşın üçün rezerv olunub")

    row = m.ParkingSession(plate=plate, spot_id=sp.id)
    db.add(row)
    db.commit()
    db.refresh(row)
    return row, sp


@app.post("/sessions/entry", response_model=s.SessionOut)
def entry(data: s.EntryIn, payload: dict = Depends(require_admin), db: Session = Depends(get_db)):
    row, sp = perform_entry(db, data.plate, data.spot_id)
    record_audit(db, payload, "vehicle_entry", f"{row.plate} yer {sp.number}")
    return to_out(row, sp.number)


def perform_exit(db: Session, plate_raw: str) -> tuple[m.ParkingSession, m.Spot | None]:
    plate = clean_plate(plate_raw)
    row = db.scalar(
        select(m.ParkingSession).where(
            m.ParkingSession.plate == plate,
            m.ParkingSession.exit_time.is_(None),
        )
    )
    if not row:
        raise HTTPException(404, "Bu nömrə içəridə deyil")
    tariff = db.get(m.Tariff, 1)
    if tariff is None:
        tariff = m.Tariff(id=1, price_per_hour=1.0, free_minutes=10)
        db.add(tariff)
        db.flush()
    row.exit_time = utcnow()
    minutes = (row.exit_time - as_utc(row.entry_time)).total_seconds() / 60
    # Pulsuz dəqiqələr ümumi müddətdən çıxılır, qalan hissə saatlarla hesablanır.
    # Aktiv abunəman varsa ödəniş 0-dır.
    billable_minutes = minutes - tariff.free_minutes
    if has_active_subscription(db, plate, row.exit_time) or billable_minutes <= 0:
        row.fee = 0
    else:
        row.fee = math.ceil(billable_minutes / 60) * float(tariff.price_per_hour)
    db.commit()
    db.refresh(row)
    sp = db.get(m.Spot, row.spot_id)
    # Yer boşaldı: gözləmə siyahısında ilk aktiv qeydi xəbərdar et.
    waiting = db.scalar(
        select(m.WaitlistEntry)
        .where(m.WaitlistEntry.is_active.is_(True), m.WaitlistEntry.notified_at.is_(None))
        .order_by(m.WaitlistEntry.created_at.asc())
    )
    if waiting:
        waiting.notified_at = utcnow()
        db.commit()
        send_telegram(
            f"Boş yer var: {sp.number if sp else row.spot_id}. "
            f"Gözləyən nömrə: {waiting.plate}"
        )
    return row, sp


@app.post("/sessions/exit", response_model=s.SessionOut)
def exit_(data: s.ExitIn, payload: dict = Depends(require_admin), db: Session = Depends(get_db)):
    row, sp = perform_exit(db, data.plate)
    record_audit(db, payload, "vehicle_exit", f"{row.plate} yer {sp.number if sp else row.spot_id} fee={row.fee}")
    return to_out(row, sp.number if sp else None)


@app.get("/sessions", response_model=list[s.SessionOut])
def sessions(plate: str = Query(default=""), payload: dict = Depends(require_admin), db: Session = Depends(get_db)):
    q = (
        select(m.ParkingSession, m.Spot.number)
        .outerjoin(m.Spot, m.ParkingSession.spot_id == m.Spot.id)
        .order_by(m.ParkingSession.entry_time.desc())
        .limit(100)
    )
    cleaned = norm(plate)
    if cleaned:
        q = q.where(m.ParkingSession.plate.ilike(f"%{cleaned}%"))
    return [to_out(row, spot_num) for row, spot_num in db.execute(q).all()]


@app.get("/my/sessions", response_model=list[s.SessionOut])
def my_sessions(payload: dict = Depends(require_auth), db: Session = Depends(get_db)):
    if payload.get("role") == "admin":
        return sessions(plate="", payload=payload, db=db)
    u = db.get(m.User, payload.get("uid"))
    if not u:
        return []
    plates = get_user_plates(db, u)
    if not plates:
        return []
    q = (
        select(m.ParkingSession, m.Spot.number)
        .outerjoin(m.Spot, m.ParkingSession.spot_id == m.Spot.id)
        .where(m.ParkingSession.plate.in_(plates))
        .order_by(m.ParkingSession.entry_time.desc())
        .limit(30)
    )
    return [to_out(row, spot_num) for row, spot_num in db.execute(q).all()]


# ---------- Reservations ----------

@app.get("/reservations", response_model=list[s.ReservationOut])
def list_reservations(payload: dict = Depends(require_auth), db: Session = Depends(get_db)):
    now = utcnow()
    q = (
        select(m.Reservation, m.Spot.number)
        .outerjoin(m.Spot, m.Reservation.spot_id == m.Spot.id)
        .where(m.Reservation.end_time >= now)
        .order_by(m.Reservation.start_time.asc())
    )
    if payload.get("role") != "admin":
        uid = payload.get("uid")
        u = db.get(m.User, uid)
        plates = get_user_plates(db, u) if u else []
        if plates:
            q = q.where(or_(m.Reservation.user_id == uid, m.Reservation.plate.in_(plates)))
        else:
            q = q.where(m.Reservation.user_id == uid)

    return [
        s.ReservationOut(
            id=r.id,
            plate=r.plate,
            spot_id=r.spot_id,
            spot_number=spot_num,
            user_id=r.user_id,
            start_time=r.start_time,
            end_time=r.end_time,
        )
        for r, spot_num in db.execute(q).all()
    ]


@app.post("/reservations", response_model=s.ReservationOut)
def reserve(
    data: s.ReservationIn,
    payload: dict = Depends(require_auth),
    db: Session = Depends(get_db),
):
    plate = clean_plate(data.plate)
    if is_blacklisted(db, plate):
        raise HTTPException(403, "Bu nömrə qara siyahıdadır, rezervasiya qadağandır")
    now = utcnow()
    if data.start_time.tzinfo is None or data.end_time.tzinfo is None:
        raise HTTPException(422, "Vaxt zonası göstərilməlidir")
    if data.end_time <= data.start_time:
        raise HTTPException(422, "Bitmə vaxtı başlanğıcdan sonra olmalıdır")
    if data.end_time <= now:
        raise HTTPException(422, "Keçmiş vaxt üçün rezervasiya olmaz")

    sp = db.get(m.Spot, data.spot_id)
    if not sp or not sp.is_active:
        raise HTTPException(404, "Yer tapılmadı və ya deaktivdir")

    if data.start_time <= now:
        occupied = db.scalar(
            select(m.ParkingSession).where(
                m.ParkingSession.spot_id == sp.id,
                m.ParkingSession.exit_time.is_(None),
                m.ParkingSession.plate != plate,
            )
        )
        if occupied:
            raise HTTPException(409, "Bu yer hazırda başqa maşın tərəfindən tutulub")

    clash = db.scalar(
        select(m.Reservation).where(
            m.Reservation.spot_id == sp.id,
            m.Reservation.start_time < data.end_time,
            m.Reservation.end_time > data.start_time,
        )
    )
    if clash:
        raise HTTPException(409, "Bu vaxtda yer artıq rezerv olunub")

    uid = payload.get("uid") if payload.get("role") == "user" else None
    r = m.Reservation(
        plate=plate,
        spot_id=sp.id,
        user_id=uid,
        start_time=data.start_time,
        end_time=data.end_time,
    )
    db.add(r)
    db.commit()
    db.refresh(r)
    send_telegram(f"Yeni rezervasiya: yer {sp.number}, nömrə {plate}")
    return s.ReservationOut(
        id=r.id,
        plate=r.plate,
        spot_id=sp.id,
        spot_number=sp.number,
        user_id=r.user_id,
        start_time=r.start_time,
        end_time=r.end_time,
    )


@app.delete("/reservations/{rid}")
def cancel_reservation(
    rid: int,
    payload: dict = Depends(require_auth),
    db: Session = Depends(get_db),
):
    r = db.get(m.Reservation, rid)
    if not r:
        raise HTTPException(404, "Rezervasiya tapılmadı")
    if payload.get("role") != "admin":
        uid = payload.get("uid")
        u = db.get(m.User, uid)
        is_owner = (r.user_id == uid) or (u and r.plate in get_user_plates(db, u))
        if not is_owner:
            raise HTTPException(403, "Yalnız öz rezervasiyanızı ləğv edə bilərsiniz")
    db.delete(r)
    db.commit()
    return {"deleted": rid}


@app.put("/reservations/{rid}/extend", response_model=s.ReservationOut)
def extend_reservation(
    rid: int,
    data: s.ExtendReservationIn,
    payload: dict = Depends(require_auth),
    db: Session = Depends(get_db),
):
    r = db.get(m.Reservation, rid)
    if not r:
        raise HTTPException(404, "Rezervasiya tapılmadı")
    if payload.get("role") != "admin":
        uid = payload.get("uid")
        u = db.get(m.User, uid)
        is_owner = (r.user_id == uid) or (u and r.plate in get_user_plates(db, u))
        if not is_owner:
            raise HTTPException(403, "Yalnız öz rezervasiyanızı uzada bilərsiniz")
    if data.end_time.tzinfo is None:
        raise HTTPException(422, "Vaxt zonası göstərilməlidir")
    now = utcnow()
    if data.end_time <= as_utc(r.start_time):
        raise HTTPException(422, "Bitmə vaxtı başlanğıcdan sonra olmalıdır")
    if data.end_time <= now:
        raise HTTPException(422, "Keçmiş vaxta uzatmaq olmaz")
    clash = db.scalar(
        select(m.Reservation).where(
            m.Reservation.spot_id == r.spot_id,
            m.Reservation.id != rid,
            m.Reservation.start_time < data.end_time,
            m.Reservation.end_time > as_utc(r.start_time),
        )
    )
    if clash:
        raise HTTPException(409, "Yeni vaxtda yer artıq rezerv olunub")
    r.end_time = data.end_time
    db.commit()
    db.refresh(r)
    sp = db.get(m.Spot, r.spot_id)
    return s.ReservationOut(
        id=r.id,
        plate=r.plate,
        spot_id=r.spot_id,
        spot_number=sp.number if sp else None,
        user_id=r.user_id,
        start_time=r.start_time,
        end_time=r.end_time,
    )


# ---------- Tariff & Stats ----------

@app.get("/tariff", response_model=s.TariffIn)
def get_tariff(db: Session = Depends(get_db)):
    t = db.get(m.Tariff, 1)
    return s.TariffIn(price_per_hour=float(t.price_per_hour), free_minutes=t.free_minutes)


@app.put("/tariff", response_model=s.TariffIn)
def set_tariff(data: s.TariffIn, payload: dict = Depends(require_admin), db: Session = Depends(get_db)):
    t = db.get(m.Tariff, 1)
    t.price_per_hour = data.price_per_hour
    t.free_minutes = data.free_minutes
    db.commit()
    record_audit(db, payload, "tariff_updated", f"{data.price_per_hour} azn/saat, {data.free_minutes} pulsuz dəq")
    return data


@app.get("/stats")
def stats(payload: dict = Depends(require_auth), db: Session = Depends(get_db)):
    spots = list_spots(db)
    today_start = (
        datetime.now(BAKU_TZ)
        .replace(hour=0, minute=0, second=0, microsecond=0)
        .astimezone(timezone.utc)
    )
    revenue = db.scalar(
        select(func.coalesce(func.sum(m.ParkingSession.fee), 0)).where(
            m.ParkingSession.exit_time >= today_start
        )
    )
    arrivals = db.scalar(
        select(func.count())
        .select_from(m.ParkingSession)
        .where(m.ParkingSession.entry_time >= today_start)
    )
    count = lambda st: sum(1 for x in spots if x.status == st)
    is_admin = payload.get("role") == "admin"
    overstay = None
    if is_admin:
        cutoff = utcnow() - timedelta(hours=24)
        overstay = int(
            db.scalar(
                select(func.count())
                .select_from(m.ParkingSession)
                .where(
                    m.ParkingSession.exit_time.is_(None),
                    m.ParkingSession.entry_time <= cutoff,
                )
            )
            or 0
        )
    return {
        "total": sum(1 for x in spots if x.is_active),
        "free": count("free"),
        "occupied": count("occupied"),
        "reserved": count("reserved"),
        "disabled": count("disabled"),
        # Gəlir və giriş sayı yalnız adminə göstərilir; istifadəçi üçün None.
        "revenue_today": float(revenue) if is_admin else None,
        "arrivals_today": int(arrivals or 0) if is_admin else None,
        "overstay_24h": overstay,
    }


# ---------- Blacklist ----------

@app.get("/admin/blacklist")
def list_blacklist(payload: dict = Depends(require_admin), db: Session = Depends(get_db)):
    rows = db.scalars(select(m.Blacklist).order_by(m.Blacklist.id.desc())).all()
    return [{"id": r.id, "plate": r.plate, "reason": r.reason, "created_by": r.created_by, "created_at": r.created_at} for r in rows]


@app.post("/admin/blacklist")
def add_blacklist(data: s.BlacklistIn, payload: dict = Depends(require_admin), db: Session = Depends(get_db)):
    plate = clean_plate(data.plate)
    if is_blacklisted(db, plate):
        raise HTTPException(409, "Bu nömrə artıq qara siyahıdadır")
    row = m.Blacklist(plate=plate, reason=(data.reason or "").strip(), created_by=actor_name(payload))
    db.add(row)
    db.commit()
    db.refresh(row)
    record_audit(db, payload, "blacklist_added", plate)
    return {"id": row.id, "plate": row.plate, "reason": row.reason}


@app.delete("/admin/blacklist/{bid}")
def remove_blacklist(bid: int, payload: dict = Depends(require_admin), db: Session = Depends(get_db)):
    row = db.get(m.Blacklist, bid)
    if not row:
        raise HTTPException(404, "Qeyd tapılmadı")
    plate = row.plate
    db.delete(row)
    db.commit()
    record_audit(db, payload, "blacklist_removed", plate)
    return {"deleted": bid}


# ---------- Subscriptions ----------

def _subscription_out(r: m.Subscription) -> dict:
    return {
        "id": r.id, "user_id": r.user_id, "plate": r.plate,
        "start_time": r.start_time, "end_time": r.end_time,
        "price": float(r.price or 0), "is_active": r.is_active,
    }


@app.post("/admin/subscriptions")
def create_subscription(data: s.SubscriptionIn, payload: dict = Depends(require_admin), db: Session = Depends(get_db)):
    plate = clean_plate(data.plate)
    user_id = data.user_id
    if user_id is None and data.username:
        u = db.scalar(select(m.User).where(m.User.username == data.username.strip().lower()))
        if not u:
            raise HTTPException(404, "İstifadəçi tapılmadı")
        user_id = u.id
    if user_id is not None and not db.get(m.User, user_id):
        raise HTTPException(404, "İstifadəçi tapılmadı")
    now = utcnow()
    sub = m.Subscription(
        user_id=user_id, plate=plate, start_time=now,
        end_time=now + timedelta(days=data.days), price=data.price, is_active=True,
    )
    db.add(sub)
    db.commit()
    db.refresh(sub)
    record_audit(db, payload, "subscription_created", f"{plate} {data.days} gün")
    return _subscription_out(sub)


@app.get("/admin/subscriptions")
def list_subscriptions(payload: dict = Depends(require_admin), db: Session = Depends(get_db)):
    rows = db.scalars(select(m.Subscription).order_by(m.Subscription.end_time.desc()).limit(200)).all()
    return [_subscription_out(r) for r in rows]


@app.get("/my/subscription")
def my_subscription(payload: dict = Depends(require_auth), db: Session = Depends(get_db)):
    if payload.get("role") != "user":
        return []
    u = db.get(m.User, payload.get("uid"))
    if not u:
        return []
    plates = get_user_plates(db, u)
    now = utcnow()
    rows = db.scalars(
        select(m.Subscription).where(
            m.Subscription.is_active.is_(True),
            m.Subscription.end_time >= now,
            or_(m.Subscription.user_id == u.id, m.Subscription.plate.in_(plates) if plates else m.Subscription.user_id == u.id),
        ).order_by(m.Subscription.end_time.desc())
    ).all()
    return [_subscription_out(r) for r in rows]


# ---------- Waitlist ----------

@app.post("/waitlist")
def join_waitlist(data: s.WaitlistIn, payload: dict = Depends(require_auth), db: Session = Depends(get_db)):
    plate = clean_plate(data.plate)
    uid = payload.get("uid") if payload.get("role") == "user" else None
    existing = db.scalar(
        select(m.WaitlistEntry).where(
            m.WaitlistEntry.plate == plate,
            m.WaitlistEntry.is_active.is_(True),
            m.WaitlistEntry.user_id == uid,
        )
    )
    if existing:
        raise HTTPException(409, "Bu nömrə artıq gözləmə siyahısındadır")
    row = m.WaitlistEntry(user_id=uid, plate=plate, zone=(data.zone or "").strip() or None)
    db.add(row)
    db.commit()
    db.refresh(row)
    return {"id": row.id, "plate": row.plate, "zone": row.zone, "created_at": row.created_at}


@app.get("/waitlist")
def list_waitlist(payload: dict = Depends(require_auth), db: Session = Depends(get_db)):
    q = select(m.WaitlistEntry).where(m.WaitlistEntry.is_active.is_(True)).order_by(m.WaitlistEntry.created_at.asc())
    if payload.get("role") != "admin":
        q = q.where(m.WaitlistEntry.user_id == payload.get("uid"))
    rows = db.scalars(q).all()
    return [
        {"id": r.id, "plate": r.plate, "zone": r.zone, "user_id": r.user_id,
         "notified_at": r.notified_at, "created_at": r.created_at}
        for r in rows
    ]


@app.delete("/waitlist/{wid}")
def leave_waitlist(wid: int, payload: dict = Depends(require_auth), db: Session = Depends(get_db)):
    row = db.get(m.WaitlistEntry, wid)
    if not row:
        raise HTTPException(404, "Qeyd tapılmadı")
    if payload.get("role") != "admin" and row.user_id != payload.get("uid"):
        raise HTTPException(403, "Yalnız öz qeydinizi silə bilərsiniz")
    row.is_active = False
    db.commit()
    return {"deleted": wid}


# ---------- Payments (manual qeyd) ----------

def _payment_out(p: m.Payment) -> dict:
    return {
        "id": p.id, "session_id": p.session_id, "user_id": p.user_id,
        "amount": float(p.amount), "method": p.method, "note": p.note,
        "created_by": p.created_by, "created_at": p.created_at,
    }


@app.post("/admin/payments")
def record_payment(data: s.PaymentIn, payload: dict = Depends(require_admin), db: Session = Depends(get_db)):
    if data.session_id is not None and not db.get(m.ParkingSession, data.session_id):
        raise HTTPException(404, "Sessiya tapılmadı")
    if data.user_id is not None and not db.get(m.User, data.user_id):
        raise HTTPException(404, "İstifadəçi tapılmadı")
    if data.session_id is None and data.user_id is None:
        raise HTTPException(422, "session_id və ya user_id göstərilməlidir")
    method = (data.method or "cash").strip().lower()
    if method not in {"cash", "card", "manual", "online"}:
        raise HTTPException(422, "Ödəniş üsulu cash/card/manual/online olmalıdır")
    payment = m.Payment(
        session_id=data.session_id, user_id=data.user_id, amount=data.amount,
        method=method, note=(data.note or "").strip(), created_by=actor_name(payload),
    )
    db.add(payment)
    db.commit()
    db.refresh(payment)
    record_audit(db, payload, "payment_recorded", f"{payment.amount} {method} sessiya={data.session_id} user={data.user_id}")
    send_telegram(f"Ödəniş qeyd olundu: {payment.amount} ({method})")
    return _payment_out(payment)


@app.get("/admin/payments")
def list_payments(session_id: int | None = Query(default=None), payload: dict = Depends(require_admin), db: Session = Depends(get_db)):
    q = select(m.Payment).order_by(m.Payment.created_at.desc()).limit(200)
    if session_id is not None:
        q = q.where(m.Payment.session_id == session_id)
    return [_payment_out(p) for p in db.scalars(q).all()]


@app.get("/my/payments")
def my_payments(payload: dict = Depends(require_auth), db: Session = Depends(get_db)):
    if payload.get("role") != "user":
        return []
    rows = db.scalars(
        select(m.Payment).where(m.Payment.user_id == payload.get("uid"))
        .order_by(m.Payment.created_at.desc()).limit(100)
    ).all()
    return [_payment_out(p) for p in rows]


# ---------- Reports / Overstay / Audit / CSV ----------

@app.get("/admin/reports")
def reports(days: int = Query(default=14, ge=1, le=90), payload: dict = Depends(require_admin), db: Session = Depends(get_db)):
    today_baku = datetime.now(BAKU_TZ).date()
    start_date = today_baku - timedelta(days=days - 1)
    start_dt = datetime(start_date.year, start_date.month, start_date.day, tzinfo=BAKU_TZ).astimezone(timezone.utc)

    def bucket_date(dt: datetime) -> str:
        return as_utc(dt).astimezone(BAKU_TZ).date().isoformat()

    daily = { (start_date + timedelta(days=i)).isoformat(): {"date": (start_date + timedelta(days=i)).isoformat(), "revenue": 0.0, "exits": 0, "arrivals": 0} for i in range(days) }
    for row in db.scalars(select(m.ParkingSession).where(m.ParkingSession.exit_time >= start_dt)).all():
        if row.exit_time:
            d = daily.get(bucket_date(row.exit_time))
            if d is not None:
                d["exits"] += 1
                d["revenue"] += float(row.fee or 0)
    for row in db.scalars(select(m.ParkingSession).where(m.ParkingSession.entry_time >= start_dt)).all():
        d = daily.get(bucket_date(row.entry_time))
        if d is not None:
            d["arrivals"] += 1

    hourly = [0] * 24
    week_start = utcnow() - timedelta(days=7)
    for row in db.scalars(select(m.ParkingSession).where(m.ParkingSession.entry_time >= week_start)).all():
        hourly[as_utc(row.entry_time).astimezone(BAKU_TZ).hour] += 1

    daily_list = [daily[k] for k in sorted(daily)]
    return {
        "days": days,
        "daily": daily_list,
        "hourly_arrivals_7d": hourly,
        "revenue_total": round(sum(d["revenue"] for d in daily_list), 2),
    }


@app.get("/admin/reports/export.csv")
def export_sessions_csv(payload: dict = Depends(require_admin), db: Session = Depends(get_db)):
    rows = db.execute(
        select(m.ParkingSession, m.Spot.number)
        .outerjoin(m.Spot, m.ParkingSession.spot_id == m.Spot.id)
        .order_by(m.ParkingSession.entry_time.desc())
        .limit(5000)
    ).all()
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["id", "plate", "spot_number", "entry_time", "exit_time", "fee"])
    for row, spot_num in rows:
        writer.writerow([row.id, row.plate, spot_num or "", row.entry_time, row.exit_time or "", row.fee if row.fee is not None else ""])
    return Response(
        content=buf.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=parking-sessions.csv"},
    )


@app.get("/admin/overstay")
def overstay_list(hours: int = Query(default=24, ge=1, le=24 * 30), payload: dict = Depends(require_admin), db: Session = Depends(get_db)):
    cutoff = utcnow() - timedelta(hours=hours)
    rows = db.execute(
        select(m.ParkingSession, m.Spot.number)
        .outerjoin(m.Spot, m.ParkingSession.spot_id == m.Spot.id)
        .where(m.ParkingSession.exit_time.is_(None), m.ParkingSession.entry_time <= cutoff)
        .order_by(m.ParkingSession.entry_time.asc())
    ).all()
    now = utcnow()
    return [
        {
            "id": row.id, "plate": row.plate, "spot_number": spot_num,
            "entry_time": row.entry_time,
            "duration_minutes": int((now - as_utc(row.entry_time)).total_seconds() // 60),
        }
        for row, spot_num in rows
    ]


@app.get("/admin/audit")
def list_audit(limit: int = Query(default=100, ge=1, le=500), payload: dict = Depends(require_admin), db: Session = Depends(get_db)):
    rows = db.scalars(select(m.AuditLog).order_by(m.AuditLog.created_at.desc()).limit(limit)).all()
    return [
        {"id": r.id, "actor": r.actor, "action": r.action, "details": r.details, "created_at": r.created_at}
        for r in rows
    ]


# ---------- QR ticket lookup ----------

@app.get("/admin/tickets/lookup")
def ticket_lookup(code: str = Query(default=""), payload: dict = Depends(require_admin), db: Session = Depends(get_db)):
    raw = (code or "").strip()
    if not raw:
        raise HTTPException(422, "Kod boş ola bilməz")
    parts = raw.split("-", 2)
    if len(parts) == 3 and parts[0] in {"RSV", "SES"}:
        kind, obj_id_s, plate_part = parts
        try:
            obj_id = int(obj_id_s)
        except ValueError:
            raise HTTPException(422, "Kod formati səhvdir")
        plate = norm(plate_part)
        if kind == "RSV":
            r = db.get(m.Reservation, obj_id)
            if not r:
                raise HTTPException(404, "Rezervasiya tapılmadı")
            sp = db.get(m.Spot, r.spot_id)
            return {"type": "reservation", "id": r.id, "plate": r.plate, "spot_number": sp.number if sp else None,
                    "start_time": r.start_time, "end_time": r.end_time, "code": raw}
        row = db.get(m.ParkingSession, obj_id)
        if not row:
            raise HTTPException(404, "Sessiya tapılmadı")
        sp = db.get(m.Spot, row.spot_id)
        return {"type": "session", "id": row.id, "plate": row.plate, "spot_number": sp.number if sp else None,
                "entry_time": row.entry_time, "exit_time": row.exit_time, "fee": float(row.fee) if row.fee is not None else None, "code": raw}
    # Plain plate fallback
    plate = clean_plate(raw)
    active = db.scalar(select(m.ParkingSession).where(m.ParkingSession.plate == plate, m.ParkingSession.exit_time.is_(None)))
    if active:
        sp = db.get(m.Spot, active.spot_id)
        return {"type": "session", "id": active.id, "plate": plate, "spot_number": sp.number if sp else None, "code": raw}
    raise HTTPException(404, "Kod və ya nömrə tapılmadı")


# ---------- Integrations (camera / barrier) ----------

def _check_integration_secret(x_integration_secret: str = Header(default="")):
    expected = (os.getenv("INTEGRATION_SECRET") or "").strip()
    if not expected:
        raise HTTPException(503, "İnteqrasiya sirri təyin olunmayıb (INTEGRATION_SECRET)")
    if not hmac.compare_digest((x_integration_secret or "").strip(), expected):
        raise HTTPException(401, "İnteqrasiya sirri səhvdir")


@app.post("/integrations/barrier")
def barrier_open(
    data: s.BarrierIn,
    x_integration_secret: str = Header(default=""),
    db: Session = Depends(get_db),
):
    _check_integration_secret(x_integration_secret)
    action = (data.action or "entry").strip().lower()
    if action == "entry":
        if data.spot_id is None:
            raise HTTPException(422, "spot_id tələb olunur")
        row, sp = perform_entry(db, data.plate, data.spot_id)
        return {"ok": True, "barrier": "open", "action": "entry", "plate": row.plate,
                "spot_number": sp.number, "ticket": ticket_code("SES", row.id, row.plate)}
    if action == "exit":
        row, sp = perform_exit(db, data.plate)
        return {"ok": True, "barrier": "open", "action": "exit", "plate": row.plate,
                "spot_number": sp.number if sp else None, "fee": float(row.fee or 0)}
    raise HTTPException(422, "action entry və ya exit olmalıdır")


@app.post("/integrations/camera/recognize")
def camera_recognize(
    data: s.CameraRecognizeIn,
    x_integration_secret: str = Header(default=""),
    db: Session = Depends(get_db),
):
    _check_integration_secret(x_integration_secret)
    plate = clean_plate(data.plate)
    active = db.scalar(
        select(m.ParkingSession).where(m.ParkingSession.plate == plate, m.ParkingSession.exit_time.is_(None))
    )
    spot_number = None
    if active:
        sp = db.get(m.Spot, active.spot_id)
        spot_number = sp.number if sp else None
    now = utcnow()
    upcoming = db.scalar(
        select(m.Reservation)
        .where(m.Reservation.plate == plate, m.Reservation.end_time >= now)
        .order_by(m.Reservation.start_time.asc())
    )
    return {
        "plate": plate,
        "inside": active is not None,
        "spot_number": spot_number,
        "blacklisted": is_blacklisted(db, plate),
        "has_subscription": has_active_subscription(db, plate, now),
        "next_reservation_start": upcoming.start_time if upcoming else None,
    }
