# Arxitektura

## Komponentlər

```
Brauzer ──► nginx (frontend:80) ──► /api/* ──► FastAPI backend:8000 ──► PostgreSQL:5432
              │  statik index.html                  │  SMTP (OTP e-mail)
              └── tək-səhifəlik frontend (JS)        └── loglar (SMTP yoxdursa OTP)
```

- **Frontend** (`frontend/index.html`): framework-süz, bütün məntiq tək fayldadır.
  Token `localStorage`-da saxlanılır, məlumat 30 saniyədən bir yenilənir.
- **Backend** (`backend/app/main.py`): bütün biznes məntiqi burada —
  auth, yerlər, sessiyalar, rezervasiyalar, tarif, statistika.
- **Mailer** (`mailer.py`): SMTP konfiqurasiya olunubsa real e-mail göndərir;
  boşdursa kodu loqa yazır və `False` qaytarır (API cavabında `dev_mode: true`).
- **Security** (`security.py`): PBKDF2-HMAC-SHA256 şifrə hash-ları, OTP-lər
  HMAC ilə hash-lanır (əsl kod bazada saxlanılmır), JWT HS256.
- **Migrations** (`migrations.py`): MVP sxem təminatı — `create_all` +
  Postgres-ə xas çatışmayan sütun/indekslərin idempotent əlavəsi.
  Production-da Alembic tövsiyə olunur.

## Məlumat modeli

| Cədvəl | Məqsəd |
|---|---|
| `users` | İstifadəçilər (username, e-mail, şifrə hash-i, nömrə, verified bayrağı) |
| `email_verifications` | OTP hash-i, bitmə vaxtı, cəhd sayı (user başına 1) |
| `spots` | Park yerləri (nömrə — unikal, zona, aktivlik) |
| `sessions` | Giriş/çıxış sessiyaları, ödəniş (`fee`) |
| `reservation` | Rezervasiyalar (spot, user, vaxt aralığı) |
| `tariffs` | Tək sətir (id=1): saatlıq qiymət + pulsuz dəqiqə |

## Statuslar

Yerin statusu hesablanır: deaktiv → `disabled`; açıq sessiya var →
`occupied`; hazırda aktiv rezervasiya var → `reserved`; əks halda `free`.

## Təhlükəsizlik modeli

- Admin: mühit dəyişəni `ADMIN_PASSWORD` (tək parol), token 8 saat.
- İstifadəçi: qeydiyyat şifrəsi (min. 8 simvol) PBKDF2 ilə hash-lanır;
  login yalnız e-mail təsdiqindən (OTP) sonra açılır; token 24 saat.
- `/stats`-da gəlir və giriş sayı yalnız adminə; istifadəçi üçün `None`.
- `/spots` və `/tariff` qəsdən açıqdır (yerlərə baxmaq üçün).
- Token ləğvi (revocation) yoxdur — bilinən məhdudiyyət.
