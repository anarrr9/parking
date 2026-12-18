import os
import ssl
import smtplib
import logging
from email.message import EmailMessage

log = logging.getLogger("parking.mailer")


def send_verification_email(to_email: str, code: str, username: str) -> bool:
    """
    SMTP konfiqurasiya olunubsa real e-mail göndərir və True qaytarır.
    SMTP boşdursa kodu konteyner loglarına yazır və False qaytarır (test rejimi).
    """
    host = os.getenv("SMTP_HOST", "").strip()
    port = int(os.getenv("SMTP_PORT", "587"))
    user = os.getenv("SMTP_USER", "").strip()
    password = os.getenv("SMTP_PASSWORD", "").strip()
    sender = os.getenv("SMTP_FROM", user).strip() or "no-reply@parking.local"

    if not host or not user or not password:
        log.warning(
            "====================================================\n"
            "[TEST REJİMİ - SMTP QOŞULMAYIB]\n"
            "E-mail: %s | İstifadəçi: %s | Doğrulama kodu: %s\n"
            "====================================================",
            to_email,
            username,
            code,
        )
        return False

    msg = EmailMessage()
    msg["Subject"] = f"Parking — Doğrulama kodunuz: {code}"
    msg["From"] = f"Parking <{sender}>"
    msg["To"] = to_email

    msg.set_content(
        f"Salam, {username}!\n\n"
        f"Parking hesabınızı təsdiqləmək üçün doğrulama kodunuz: {code}\n"
        f"Kod 10 dəqiqə ərzində etibarlıdır.\n\n"
        f"Əgər bu sorğunu siz etməmisinizsə, bu məktubu nəzərə almayın."
    )
    msg.add_alternative(
        f"""
        <div style="font-family:Arial,sans-serif;max-width:460px;margin:auto;padding:24px;border:1px solid #d3d8dc;border-radius:12px;background:#f8f9fa;color:#1b1e22">
          <h2 style="margin:0 0 12px;color:#1f2329">Parking — E-mail təsdiqi</h2>
          <p style="margin:0 0 16px">Salam, <b>{username}</b>! Hesabınızı aktivləşdirmək üçün aşağıdakı 6 rəqəmli kodu daxil edin:</p>
          <div style="font-size:34px;font-weight:700;letter-spacing:8px;text-align:center;padding:16px;background:#1f2329;color:#f2c230;border-radius:8px;margin-bottom:16px">
            {code}
          </div>
          <p style="margin:0;font-size:13px;color:#6a727c">Kod 10 dəqiqə ərzində etibarlıdır. Əgər qeydiyyatdan keçməmisinizsə, bu məktubu silə bilərsiniz.</p>
        </div>
        """,
        subtype="html",
    )

    context = ssl.create_default_context()
    if port == 465:
        with smtplib.SMTP_SSL(host, port, timeout=15, context=context) as server:
            server.login(user, password)
            server.send_message(msg)
    else:
        with smtplib.SMTP(host, port, timeout=15) as server:
            server.ehlo()
            server.starttls(context=context)
            server.ehlo()
            server.login(user, password)
            server.send_message(msg)
    return True
