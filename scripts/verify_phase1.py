"""End-to-end verification script for Kasirin Phase 1 MVP against live PostgreSQL & MinIO."""

from pathlib import Path
import sys
import uuid

from fastapi.testclient import TestClient
from sqlalchemy import delete, select

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.core.database import SessionLocal  # noqa: E402
from app.core.minio_client import minio_storage  # noqa: E402
from app.main import app  # noqa: E402
from app.models.auth import Tenant  # noqa: E402

# Minimal valid 1x1 PNG bytes
SAMPLE_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0"
    b"\x00\x00\x03\x01\x01\x00\xc9\xfe\x92\xef\x00\x00\x00\x00IEND\xaeB`\x82"
)


def main() -> None:
    suffix = uuid.uuid4().hex[:6]
    test_email = f"verify_{suffix}@kasirin-test.id"
    created_tenant_id: str | None = None
    minio_keys_to_clean: list[str] = []

    try:
        with TestClient(app) as client:
            # 1. Health Check (Postgres + MinIO)
            r = client.get("/health")
            assert r.status_code == 200, f"/health failed: {r.text}"
            health = r.json()
            assert health["postgres"]["ok"] is True, f"Postgres unhealthy: {health}"
            assert health["minio"]["ok"] is True, f"MinIO unhealthy: {health}"
            print("[OK] /health -> Postgres & MinIO connected")

            # 2. Register Tenant (Paket Biasa, max 5 users)
            r = client.post(
                "/api/v1/auth/register",
                json={
                    "tenant_name": f"Toko Uji {suffix}",
                    "business_type": "kelontong",
                    "phone": "081234567890",
                    "address": "Jl. Uji Coba No. 1",
                    "full_name": "Owner Uji",
                    "username": f"owner_{suffix}",
                    "email": test_email,
                    "password": "password123",
                    "plan_code": "biasa",
                },
            )
            assert r.status_code == 201, f"Register failed: {r.text}"
            reg_data = r.json()
            created_tenant_id = reg_data["me"]["tenant"]["id"]
            token = reg_data["tokens"]["access_token"]
            headers = {"Authorization": f"Bearer {token}"}
            print(f"[OK] Register tenant {created_tenant_id} (Paket Biasa)")

            # 3. Login & /auth/me
            r = client.post(
                "/api/v1/auth/login",
                json={"identifier": test_email, "password": "password123"},
            )
            assert r.status_code == 200, f"Login failed: {r.text}"
            token = r.json()["tokens"]["access_token"]
            headers = {"Authorization": f"Bearer {token}"}

            r = client.get("/api/v1/auth/me", headers=headers)
            assert r.status_code == 200 and r.json()["plan"]["code"] == "biasa"
            print("[OK] Login & /auth/me verified")

            # 4. Create Category & Product + Upload Product Image to MinIO
            r = client.post("/api/v1/categories", json={"category_name": "Sembako Uji"}, headers=headers)
            assert r.status_code == 201, f"Create category failed: {r.text}"
            cat_id = r.json()["id"]

            r = client.post(
                "/api/v1/products",
                json={
                    "category_id": cat_id,
                    "sku": f"SKU-{suffix}",
                    "barcode": f"899{suffix}",
                    "product_name": "Beras Uji 5kg",
                    "product_size": "5kg",
                    "unit": "sak",
                    "cost_price": 60000,
                    "selling_price": 72000,
                    "current_stock": 10,
                },
                headers=headers,
            )
            assert r.status_code == 201, f"Create product failed: {r.text}"
            product_id = r.json()["id"]

            r = client.post(
                f"/api/v1/products/{product_id}/image",
                files={"file": ("beras.png", SAMPLE_PNG, "image/png")},
                headers=headers,
            )
            assert r.status_code == 200, f"Upload product image failed: {r.text}"
            img_key = r.json()["img_object_key"]
            img_url = r.json()["img_url"]
            assert img_key and minio_storage.object_exists(img_key)
            minio_keys_to_clean.append(img_key)

            r_img = client.get(img_url)
            assert r_img.status_code == 200 and r_img.content == SAMPLE_PNG
            print(f"[OK] Product created & image stored/read via MinIO ({img_key})")

            # 5. User Seat Quota & Add-On Test (Biasa max_users=5; owner is 1st)
            for idx in range(2, 6):
                r = client.post(
                    "/api/v1/users",
                    json={
                        "username": f"kasir{idx}_{suffix}",
                        "email": f"kasir{idx}_{suffix}@kasirin-test.id",
                        "full_name": f"Kasir {idx}",
                        "password": "password123",
                        "role_code": "kasir",
                    },
                    headers=headers,
                )
                assert r.status_code == 201, f"Create kasir {idx} failed: {r.text}"

            # 6th user must fail with 403 USER_LIMIT_REACHED
            r_limit = client.post(
                "/api/v1/users",
                json={
                    "username": f"kasir6_{suffix}",
                    "email": f"kasir6_{suffix}@kasirin-test.id",
                    "full_name": "Kasir 6",
                    "password": "password123",
                    "role_code": "kasir",
                },
                headers=headers,
            )
            assert r_limit.status_code == 403 and r_limit.json()["detail"]["code"] == "USER_LIMIT_REACHED", (
                f"Expected 403 USER_LIMIT_REACHED, got {r_limit.status_code}: {r_limit.text}"
            )
            print("[OK] User quota limit (5/5) enforced -> 403 USER_LIMIT_REACHED")

            # Purchase +1 User Add-On
            r_addon = client.post(
                "/api/v1/subscriptions/addons",
                json={"quantity": 1, "payment_method": "qris", "auto_activate": True},
                headers=headers,
            )
            assert r_addon.status_code == 201 and r_addon.json()["quota"]["effective_max_users"] == 6

            # Now 6th user must succeed
            r_6 = client.post(
                "/api/v1/users",
                json={
                    "username": f"kasir6_{suffix}",
                    "email": f"kasir6_{suffix}@kasirin-test.id",
                    "full_name": "Kasir 6",
                    "password": "password123",
                    "role_code": "kasir",
                },
                headers=headers,
            )
            assert r_6.status_code == 201, f"6th user after add-on failed: {r_6.text}"
            print("[OK] Add-On +1 user activated -> 6th user created")

            # 6. POS Checkout (qty=2) -> Stock 10->8 + PDF Receipt in MinIO
            r_tx = client.post(
                "/api/v1/pos/transactions",
                json={
                    "items": [{"product_id": product_id, "qty": 2, "discount_amount": 0}],
                    "discount_amount": 0,
                    "tax_amount": 0,
                    "payment_method": "cash",
                    "amount_paid": 150000,
                },
                headers=headers,
            )
            assert r_tx.status_code == 201, f"Checkout failed: {r_tx.text}"
            tx_data = r_tx.json()
            assert tx_data["total_amount"] == 144000.0
            assert tx_data["change_amount"] == 6000.0
            receipt_key = tx_data["receipt_object_key"]
            assert receipt_key and minio_storage.object_exists(receipt_key)
            minio_keys_to_clean.append(receipt_key)

            # Verify stock deducted to 8
            r_prods = client.get("/api/v1/products", headers=headers)
            prod_after = next(p for p in r_prods.json() if p["id"] == product_id)
            assert prod_after["current_stock"] == 8, f"Expected stock 8, got {prod_after['current_stock']}"

            # Verify receipt-url & PDF download via proxy
            r_url = client.get(f"/api/v1/pos/transactions/{tx_data['id']}/receipt-url", headers=headers)
            assert r_url.status_code == 200
            url_data = r_url.json()
            assert "http://" in url_data["presigned_url"] or "https://" in url_data["presigned_url"]
            r_pdf = client.get(url_data["proxy_url"])
            assert r_pdf.status_code == 200 and r_pdf.content.startswith(b"%PDF")
            print(f"[OK] POS checkout, stock deduction (10->8) & MinIO PDF receipt ({receipt_key}) verified")

            # 7. Dashboard Summary
            r_dash = client.get("/api/v1/dashboard/summary", headers=headers)
            assert r_dash.status_code == 200
            dash = r_dash.json()
            assert dash["today_revenue"] == 144000.0
            assert dash["today_transactions"] == 1
            print("[OK] /dashboard/summary verified")

            print("\nALL PHASE 1 END-TO-END CHECKS PASSED!")

    finally:
        # Clean up test objects in MinIO & test tenant in PostgreSQL
        for key in minio_keys_to_clean:
            minio_storage.delete_object(key)
        if created_tenant_id:
            db = SessionLocal()
            try:
                tid = uuid.UUID(created_tenant_id)
                tenant_obj = db.execute(select(Tenant).where(Tenant.id == tid)).scalar_one_or_none()
                if tenant_obj:
                    db.execute(delete(Tenant).where(Tenant.id == tid))
                    db.commit()
                    print(f"[CLEANUP] Removed test tenant {created_tenant_id} and {len(minio_keys_to_clean)} MinIO objects")
            finally:
                db.close()


if __name__ == "__main__":
    main()
