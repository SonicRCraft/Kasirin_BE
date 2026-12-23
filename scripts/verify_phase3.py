"""End-to-end verification script for KiosHub Phase 3 (PWA Offline POS Idempotency & Batch Sync)."""

from datetime import datetime, timedelta, timezone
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


def main() -> None:
    suffix = uuid.uuid4().hex[:6]
    owner_email = f"owner3_{suffix}@kioshub-test.id"
    created_tenant_id: str | None = None
    minio_keys_to_clean: list[str] = []

    try:
        with TestClient(app) as client:
            # 1. Register tenant (Paket Premium) & create product with stock=10
            r = client.post(
                "/api/v1/auth/register",
                json={
                    "tenant_name": f"Toko Offline {suffix}",
                    "business_type": "kelontong",
                    "phone": "081233334444",
                    "address": "Jl. Offline Jaya No. 3",
                    "full_name": "Owner Offline",
                    "username": f"owner3_{suffix}",
                    "email": owner_email,
                    "password": "password123",
                    "plan_code": "premium",
                },
            )
            assert r.status_code == 201, r.text
            created_tenant_id = r.json()["me"]["tenant"]["id"]
            headers = {"Authorization": f"Bearer {r.json()['tokens']['access_token']}"}

            r_prod = client.post(
                "/api/v1/products",
                json={
                    "product_name": "Gula Pasir 1kg",
                    "unit": "bungkus",
                    "cost_price": 15000,
                    "selling_price": 17500,
                    "current_stock": 10,
                },
                headers=headers,
            )
            assert r_prod.status_code == 201, r_prod.text
            product_id = r_prod.json()["id"]

            # 2. Idempotency check on /pos/transactions with repeated client_tx_id
            idem_id = f"client-{uuid.uuid4()}"
            r1 = client.post(
                "/api/v1/pos/transactions",
                json={
                    "client_tx_id": idem_id,
                    "items": [{"product_id": product_id, "qty": 2, "discount_amount": 0}],
                    "discount_amount": 0,
                    "tax_amount": 0,
                    "payment_method": "cash",
                    "amount_paid": 40000,
                },
                headers=headers,
            )
            assert r1.status_code == 201, r1.text
            tx1 = r1.json()
            if tx1.get("receipt_object_key"):
                minio_keys_to_clean.append(tx1["receipt_object_key"])

            r2 = client.post(
                "/api/v1/pos/transactions",
                json={
                    "client_tx_id": idem_id,
                    "items": [{"product_id": product_id, "qty": 2, "discount_amount": 0}],
                    "discount_amount": 0,
                    "tax_amount": 0,
                    "payment_method": "cash",
                    "amount_paid": 40000,
                },
                headers=headers,
            )
            assert r2.status_code == 201, r2.text
            tx2 = r2.json()
            assert tx1["id"] == tx2["id"] and tx1["invoice_number"] == tx2["invoice_number"]

            # Stock must only be deducted once: 10 -> 8
            stock_now = client.get("/api/v1/products", headers=headers).json()[0]["current_stock"]
            assert stock_now == 8, f"Expected stock 8 after idempotent retry, got {stock_now}"
            print("[OK] Checkout idempotency (client_tx_id) prevented duplicate deduction (10 -> 8)")

            # 3. Batch offline sync with 3 items:
            #    - item A: valid new offline tx (qty=3 -> stock 8 -> 5)
            #    - item B: duplicate client_tx_id (`idem_id`) -> already_synced
            #    - item C: qty=999 exceeding remaining stock -> failed (isolated!)
            offline_id_ok = f"offline-{uuid.uuid4()}"
            offline_id_fail = f"offline-{uuid.uuid4()}"
            earlier_time = (datetime.now(timezone.utc) - timedelta(minutes=15)).isoformat()

            r_sync = client.post(
                "/api/v1/pos/transactions/sync",
                json={
                    "transactions": [
                        {
                            "client_tx_id": offline_id_ok,
                            "transacted_at": earlier_time,
                            "items": [{"product_id": product_id, "qty": 3, "discount_amount": 0}],
                            "discount_amount": 0,
                            "tax_amount": 0,
                            "payment_method": "qris",
                            "amount_paid": 52500,
                        },
                        {
                            "client_tx_id": idem_id,
                            "items": [{"product_id": product_id, "qty": 2, "discount_amount": 0}],
                            "discount_amount": 0,
                            "tax_amount": 0,
                            "payment_method": "cash",
                            "amount_paid": 40000,
                        },
                        {
                            "client_tx_id": offline_id_fail,
                            "items": [{"product_id": product_id, "qty": 999, "discount_amount": 0}],
                            "discount_amount": 0,
                            "tax_amount": 0,
                            "payment_method": "cash",
                            "amount_paid": 20000000,
                        },
                    ]
                },
                headers=headers,
            )
            assert r_sync.status_code == 200, r_sync.text
            sync_data = r_sync.json()
            assert sync_data["synced_count"] == 1
            assert sync_data["already_synced_count"] == 1
            assert sync_data["failed_count"] == 1
            assert sync_data["results"][0]["status"] == "synced"
            assert sync_data["results"][1]["status"] == "already_synced"
            assert sync_data["results"][2]["status"] == "failed"
            assert sync_data["results"][2]["error_code"] == "INSUFFICIENT_STOCK"

            synced_tx = sync_data["results"][0]["transaction"]
            assert synced_tx and synced_tx["receipt_object_key"]
            assert minio_storage.object_exists(synced_tx["receipt_object_key"])
            minio_keys_to_clean.append(synced_tx["receipt_object_key"])

            # Verify stock is now 8 - 3 = 5
            stock_after_sync = client.get("/api/v1/products", headers=headers).json()[0]["current_stock"]
            assert stock_after_sync == 5, f"Expected stock 5, got {stock_after_sync}"
            print("[OK] Batch /pos/transactions/sync handled synced + already_synced + isolated failed item")

            # 4. Verify audit_logs contains offline_synced=True metadata
            r_logs = client.get("/api/v1/audit-logs?module=pos", headers=headers)
            assert r_logs.status_code == 200
            offline_logs = [
                l for l in r_logs.json()["items"] if l["metadata_json"].get("offline_synced") is True
            ]
            assert len(offline_logs) == 1
            print("[OK] Audit Log captured offline_synced=True metadata")

            print("\nALL PHASE 3 END-TO-END CHECKS PASSED!")

    finally:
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
