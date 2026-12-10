# Kasirin Backend (`Kasirin_BE`)

Backend API untuk platform **Kasirin** — Web SaaS Kasir (POS) & Manajemen Stok UMKM berbasis **FastAPI**, **PostgreSQL**, **MinIO S3**, dan **Alembic**.

Repository: `https://github.com/SonicRCraft/Kasirin_BE.git`

---

## Tech Stack

- **Framework**: FastAPI (`uvicorn`)
- **ORM & Migrasi**: SQLAlchemy 2.0, Alembic, driver `pg8000`
- **Database**: PostgreSQL
- **Object Storage**: MinIO (S3-compatible) untuk media produk & aset toko
- **Autentikasi & Keamanan**: `PyJWT` (Access Token + Refresh Token rotation) & password hashing `scrypt`
- **Validasi & Konfigurasi**: `pydantic` & `pydantic-settings`
- **Generator PDF**: `reportlab` (cetak struk PDF)
- **Testing Client**: `httpx`

---

## Cara Kerja & Arsitektur

1. **Multi-Tenant & RBAC**:
   - Setiap toko direpresentasikan sebagai *tenant* terisolasi (`tenant_id`).
   - Akses endpoint dilindungi JWT Bearer Token dan pengecekan *permission* berbasis role (`owner`, `kasir`, `gudang`, `superadmin`) melalui dependency di `app/core/deps.py`.
2. **Startup Lifespan (`app/main.py`)**:
   - Saat server menyala, fungsi `lifespan` otomatis menjalankan `seed_core_data(db)` untuk memastikan data permission dan paket langganan inti tersedia, serta memanggil `minio_storage.ensure_bucket()` untuk memastikan bucket MinIO siap digunakan.
3. **Alur Request & Service Layer**:
   - Request masuk ke router versi `/api/v1` (`app/api/v1/`), divalidasi oleh schema Pydantic (`app/schemas/`), lalu diproses di service layer (`app/services/`) yang berinteraksi dengan model SQLAlchemy (`app/models/`) dan PostgreSQL.
4. **Fitur Utama Backend**:
   - **POS & Offline Batch Sync**: Mendukung transaksi kasir online maupun sinkronisasi batch offline secara idempoten menggunakan `client_tx_id`, serta pembuatan struk PDF via `reportlab`.
   - **Inventory (Paket Premium)**: Perhitungan **EOQ (Economic Order Quantity)** & **ROP (Reorder Point)**, kartu stok, *stock opname*, serta manajemen supplier dan *Purchase Order (PO)*.
   - **Audit Log**: Pencatatan aktivitas penting pengguna/toko ke tabel audit.
   - **Media**: Upload dan akses file media melalui MinIO S3 dengan signature HMAC.

### Struktur Folder

```text
backend/
├── alembic/                 # Konfigurasi & versi migrasi database Alembic
├── app/
│   ├── api/v1/              # Endpoint REST API v1
│   ├── core/                # Config (.env), database, deps, security, MinIO client
│   ├── models/              # Model SQLAlchemy (auth, pos, inventory, subscription, audit)
│   ├── schemas/             # Schema Pydantic request/response
│   ├── services/            # Business logic (auth, pos, inventory, audit, pdf, seed)
│   └── main.py              # Entrypoint FastAPI, lifespan, CORS, /health
├── scripts/                 # Skrip verifikasi end-to-end (Fase 1, 2, 3)
├── alembic.ini
├── requirements.txt
└── .env.example
```

### Daftar Endpoint Utama

Base prefix API: `/api/v1` (dapat diubah via `API_V1_PREFIX`).

| Prefix | Modul | Keterangan |
| :--- | :--- | :--- |
| `/health` | Health Check | Cek status koneksi PostgreSQL dan bucket MinIO |
| `/docs` | Swagger UI | Dokumentasi interaktif OpenAPI |
| `/api/v1/auth` | `auth.py` | Register, login, refresh token, logout |
| `/api/v1/tenant` | `tenants.py` | Profil & pengaturan toko |
| `/api/v1/users` | `users.py` | Manajemen user toko & kuota user |
| `/api/v1/roles` | `users.py` | Daftar role (memerlukan permission `user.manage`) |
| `/api/v1/subscriptions` | `subscriptions.py` | Paket langganan & add-on kuota user |
| `/api/v1/categories` | `categories.py` | Kategori produk |
| `/api/v1/products` | `products.py` | Manajemen produk & harga |
| `/api/v1/pos` | `pos.py` | Transaksi kasir, riwayat, batch sync offline, struk PDF |
| `/api/v1/dashboard` | `dashboard.py` | Ringkasan penjualan & statistik toko |
| `/api/v1/inventory` | `inventory.py` | EOQ, ROP, kartu stok, stock opname, supplier, PO (Premium) |
| `/api/v1/audit-logs` | `audit_logs.py` | Log aktivitas toko |
| `/api/v1/media` | `media.py` | Upload & akses media di MinIO |

---

## Prasyarat

- **Python** 3.11 atau lebih baru
- **PostgreSQL** (lokal atau server/container) beserta database kosong (misalnya `kasir`)
- **MinIO** server yang berjalan (untuk object storage)

---

## Instalasi

### 1. Clone Repository
```bash
git clone https://github.com/SonicRCraft/Kasirin_BE.git
cd Kasirin_BE
```
*(Jika menggunakan monorepo lokal, cukup masuk ke folder `cd backend`.)*

### 2. Buat & Aktifkan Virtual Environment
**Windows (PowerShell):**
```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
```

**Linux / macOS:**
```bash
python3 -m venv .venv
source .venv/bin/activate
```

### 3. Install Dependencies
```bash
pip install -r requirements.txt
```

### 4. Konfigurasi Environment (`.env`)
Salin `.env.example` menjadi `.env`:

**Windows (PowerShell):**
```powershell
Copy-Item .env.example .env
```

**Linux / macOS:**
```bash
cp .env.example .env
```

Lalu sesuaikan nilai di `.env`:

| Variabel | Contoh / Default | Keterangan |
| :--- | :--- | :--- |
| `APP_NAME` | `Kasirin API` | Nama aplikasi di Swagger/FastAPI |
| `API_V1_PREFIX` | `/api/v1` | Prefix URL endpoint API v1 |
| `DATABASE_HOST` | `localhost` | Host server PostgreSQL |
| `DATABASE_PORT` | `5432` | Port PostgreSQL |
| `DATABASE_NAME` | `kasir` | Nama database PostgreSQL |
| `DATABASE_USER` | `postgres` | Username database PostgreSQL |
| `DATABASE_PASS` | *(isi password)* | Password database PostgreSQL |
| `MINIO_URL` | `localhost:9000` | Alamat endpoint MinIO (`host:port`) |
| `MINIO_ACCESS_KEY` | *(isi access key)* | Access key MinIO |
| `MINIO_SECRET_KEY` | *(isi secret key)* | Secret key MinIO |
| `MINIO_BUCKET_NAME` | `kasir` | Nama bucket MinIO |
| `MINIO_SECURE` | `False` | `True` jika MinIO menggunakan HTTPS, `False` untuk HTTP lokal |
| `JWT_SECRET_KEY` | *(wajib diganti)* | Secret key acak panjang untuk menandatangani JWT & HMAC |
| `JWT_ALGORITHM` | `HS256` | Algoritma JWT |
| `ACCESS_TOKEN_EXPIRE_MINUTES` | `60` | Masa berlaku access token (menit) |
| `REFRESH_TOKEN_EXPIRE_DAYS` | `30` | Masa berlaku refresh token (hari) |
| `CORS_ORIGINS` | `http://localhost:5173,...` | Daftar origin frontend yang diizinkan (pisahkan dengan koma) |

> **Peringatan Keamanan:** Selalu ganti `JWT_SECRET_KEY`, `DATABASE_PASS`, `MINIO_ACCESS_KEY`, dan `MINIO_SECRET_KEY` dengan nilai yang kuat sebelum deployment, dan **jangan pernah** meng-commit file `.env` ke Git.

### 5. Jalankan Migrasi Database
Pastikan database PostgreSQL sudah dibuat dan service PostgreSQL aktif, lalu jalankan:
```bash
alembic upgrade head
```

---

## Cara Menjalankan (Run)

### Mode Development (Auto-Reload)
**Windows (PowerShell):**
```powershell
.\.venv\Scripts\uvicorn.exe app.main:app --reload --host 0.0.0.0 --port 8000
```

**Linux / macOS (dengan venv aktif):**
```bash
uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
```

### Mode Production
```bash
uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 2
```

Setelah berjalan, verifikasi melalui browser atau HTTP client:
- **Health Check**: `http://127.0.0.1:8000/health` (pastikan `postgres.ok` dan `minio.ok` bernilai `true`)
- **Swagger API Docs**: `http://127.0.0.1:8000/docs`

---

## Verifikasi End-to-End (Opsional)

Untuk menguji alur Fase 1, Fase 2, dan Fase 3 (pastikan server backend, PostgreSQL, dan MinIO sedang berjalan):

```bash
python scripts/verify_phase1.py
python scripts/verify_phase2.py
python scripts/verify_phase3.py
```
