# Parking — İdarəetmə və Rezervasiya Sistemi

Parkinq yerlərinin canlı izlənməsi, giriş/çıxış uçotu, saatlıq tariflə ödəniş
hesablaması və əvvəlcədən rezervasiya üçün veb tətbiq.

- **Backend:** FastAPI + SQLAlchemy + PostgreSQL (`backend/app/`)
- **Frontend:** tək fayllıq HTML/CSS/JS (`frontend/index.html`), nginx arxasında
- **İnfrastruktur:** Docker Compose (db + backend + frontend)

## Tez başlama (Docker)

```bash
cp .env.example .env
# .env-i redaktə et: DB_PASSWORD, SECRET_KEY, ADMIN_PASSWORD-u dəyiş.
# DB_HOST=db olaraq qalmalıdır (compose servisi).
docker compose up -d --build
```

- Frontend: http://localhost/
- Backend birbaşa: http://localhost:8000/health

> Dayandırmaq: `docker compose down` · Məlumatları silmək də istəyirsənsə: `docker compose down -v`

## Backend-i compose-suz işə salmaq (lokal geliştirme)

PostgreSQL-in özü işlək olmalıdır, sonra:

```bash
cd backend
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
# .env-dən dəyişənləri ixrac et və ya DATABASE_URL-i birbaşa ver:
export $(grep -v '^#' ../.env | xargs)   # DB_HOST=localhost olmalı
uvicorn app.main:app --reload --port 8000
```

Dəyişənlər: `DATABASE_URL` verilsə, `DB_*` əvəzinə ondan istifadə olunur
(testlər belə işləyir).

## Testlər

```bash
cd backend
pip install -r requirements.txt -r requirements-dev.txt
pytest -q
```

Testlər müvəqqəti SQLite bazasında işləyir — Postgres tələb olunmur.
SMTP mock olunur: OTP kodları testdə tutulur.

Docker ilə inteqrasiya variantı (boş, müvəqqəti baza):

```bash
docker compose -f docker-compose.test.yml up -d --build
curl http://localhost:8000/health
docker compose -f docker-compose.test.yml down -v
```

Yardımçı scriptlər: `scripts/run_tests.sh`, `scripts/smoke_test.sh` (bax `docs/`).

## API-yə ümumi baxış

| Metod | Yol | Qoruma | Təsvir |
|---|---|---|---|
| GET | `/health` | açıq | Sağlamlıq |
| POST | `/auth/login` | açıq | Admin girişi (parol) |
| POST | `/auth/register` | açıq | İstifadəçi qeydiyyatı (OTP göndərilir) |
| POST | `/auth/verify-email` | açıq | OTP ilə e-mail təsdiqi |
| POST | `/auth/resend-code` | açıq | Kodun yenidən göndərilməsi (60 san) |
| POST | `/auth/user-login` | açıq | İstifadəçi girişi |
| GET/PUT | `/auth/me` | token | Profil |
| GET | `/spots` | açıq | Yerlər və statuslar |
| POST/PUT/DELETE | `/spots`, `/spots/{id}` | admin | Yer idarəetməsi |
| POST | `/sessions/entry`, `/sessions/exit` | admin | Maşın sal / çıxar və ödəniş hesabla |
| GET | `/sessions` | admin | Bütün sessiyalar (nömrə ilə axtarış) |
| GET | `/my/sessions` | token | Mənim tarixçəm |
| GET/POST | `/reservations` | token | Rezervasiya |
| DELETE | `/reservations/{id}` | token | Rezervasiyanı ləğv et (sahibi/admin) |
| GET | `/tariff` | açıq | Tarif (qiymət + pulsuz dəqiqə) |
| PUT | `/tariff` | admin | Tarifi dəyiş |
| GET | `/stats` | token | Statistika; gəlir/girişlər **yalnız adminə** |

## Pul hesabı qaydası

Ümumi qalma müddətindən pulsuz dəqiqələr (`free_minutes`, standart 10) çıxılır;
qalan hissə saatlarla (yuxarı yuvarlatmaqla) hesablanır:
`fee = ceil((minutes - free_minutes) / 60) * price_per_hour`.
Məs: 70 dəq, 10 pulsuz, 1 ₼/saat → 60 dəq = **1 ₼**.

## Konfiqurasiya (`.env`)

Bütün açarlar `.env.example`-da izah olunub. Əsas məqamlar:

- Compose ilə: `DB_HOST=db`; compose-suz: `DB_HOST=localhost`.
- Compose, DB xidmətinin `POSTGRES_*` dəyərlərini `.env`-dəki `DB_*`-dən götürür —
  parollar hər yerdə eyni olmalıdır.
- SMTP boşdursa, doğrulama kodları **e-mailə yox, server loquna** yazılır
  (test rejimi): `docker compose logs backend`.

## Layihə strukturu

```
backend/app/      main.py (API), models.py, schemas.py, db.py, security.py, mailer.py, migrations.py
backend/tests/    pytest testləri (SQLite)
frontend/         index.html + nginx.conf
docs/             əlavə sənədlər
scripts/          run_tests.sh, smoke_test.sh
docker-compose.yml / docker-compose.test.yml
```

## Production qeydləri (bilinən məhdudiyyətlər)

- **Migrations:** Hazırda sxem `migrations.ensure_schema()` ilə idempotent
  şəkildə təmin olunur (create_all + Postgres ALTER-ləri). Production-a
  çıxarkən Alembic-ə keçmək tövsiyə olunur.
- **Token ləğvi:** JWT-lər müddəti bitənə qədər etibarlıdır; logout serverdə
  token-i ləğv etmir (yalnız frontend-də silinir).
- **Admin:** tək paylaşılan parol (`ADMIN_PASSWORD`). Çox-adminli sistemə
  keçiddə ayrıca admin hesabları lazımdır.
- `.env` faylını heç vaxt git-ə commit etmə (`.gitignore`-da var).
