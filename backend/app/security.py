import os
import hmac
import hashlib
import secrets
from datetime import datetime, timedelta, timezone
import jwt
from fastapi import Depends, Header, HTTPException

SECRET = os.environ["SECRET_KEY"]
ADMIN_PASSWORD = os.environ["ADMIN_PASSWORD"]


def check_password(pw: str) -> bool:
    return hmac.compare_digest(pw.encode("utf-8"), ADMIN_PASSWORD.encode("utf-8"))


def hash_password(pw: str) -> str:
    salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", pw.encode("utf-8"), salt.encode("utf-8"), 120000)
    return f"{salt}${dk.hex()}"


def verify_password(pw: str, stored: str) -> bool:
    try:
        salt, expected = stored.split("$", 1)
    except ValueError:
        return False
    dk = hashlib.pbkdf2_hmac("sha256", pw.encode("utf-8"), salt.encode("utf-8"), 120000)
    return hmac.compare_digest(dk.hex(), expected)


def generate_otp() -> str:
    return f"{secrets.randbelow(1_000_000):06d}"


def hash_otp(user_id: int, code: str) -> str:
    return hmac.new(
        SECRET.encode("utf-8"),
        f"{user_id}:{code}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def verify_otp(user_id: int, code: str, stored_hash: str) -> bool:
    return hmac.compare_digest(hash_otp(user_id, code), stored_hash)


def create_token(sub: str = "admin", role: str = "admin", uid: int | None = None,
                 admin_id: int | None = None) -> str:
    hours = 8 if role == "admin" else 24
    exp = datetime.now(timezone.utc) + timedelta(hours=hours)
    payload = {"sub": sub, "role": role, "exp": exp}
    if uid is not None:
        payload["uid"] = uid
    if admin_id is not None:
        payload["aid"] = admin_id
    return jwt.encode(payload, SECRET, algorithm="HS256")


def require_auth(authorization: str = Header(default="")) -> dict:
    parts = authorization.strip().split(" ", 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        raise HTTPException(401, "Giriş tələb olunur")
    token = parts[1].strip()
    try:
        payload = jwt.decode(token, SECRET, algorithms=["HS256"])
    except jwt.PyJWTError:
        raise HTTPException(401, "Sessiya etibarsızdır və ya bitib")
    if "role" not in payload and payload.get("sub") == "admin":
        payload["role"] = "admin"
    return payload


def require_admin(payload: dict = Depends(require_auth)) -> dict:
    if payload.get("role") != "admin":
        raise HTTPException(403, "Bu əməliyyat yalnız admin üçündür")
    return payload
