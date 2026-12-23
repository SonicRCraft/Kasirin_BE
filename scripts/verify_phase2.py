"""End-to-end verification script for KiosHub Phase 2 (EOQ/ROP, PO, Opname, Audit Log, Role Rules)."""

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
    owner_email = f"owner2_{suffix}@kioshub-test.id"
    created_tenant_id: str | None = None
    minio_keys_to_clean: list[str] = []

    try:
        with TestClient(app) as client:
            # 1. Register Tenant on Paket Biasa
            r = client.post(
                "/api/v1/auth/register",
                json={
                    "tenant_name": f"Toko Fase2 {suffix}",
                    "business_type": "sembako",
                    "phone": "081299990000",
                    "address": "Jl. Uji Fase 2",
                    "full_name": "Owner Fase2",
                    "username": f"owner2_{suffix}",
                    "email": owner_email,
                    "password": "password123",
                    "plan_code": "biasa",
                },
            )
            assert r.status_code == 201, f"Register failed: {r.text}"
            created_tenant_id = r.json()["me"]["tenant"]["id"]
            owner_headers = {"Authorization": f"Bearer {r.json()['tokens']['access_token']}"}

            # 2. Non-Premium: GET /roles must NOT include admin_gudang & POST /users with admin_gudang must 403
            r_roles = client.get("/api/v1/roles", headers=owner_headers)
            assert r_roles.status_code == 200
            role_codes = [role["code"] for role in r_roles.json()]
            assert "admin_gudang" not in role_codes, f"admin_gudang leaked on Biasa: {role_codes}"

            r_bad_user = client.post(
                "/api/v1/users",
                json={
                    "username": f"gudang_fail_{suffix}",
                    "email": f"gudang_fail_{suffix}@kioshub-test.id",
                    "full_name": "Staff Gagal",
                    "password": "password123",
                    "role_code": "admin_gudang",
                },
                headers=owner_headers,
            )
            assert r_bad_user.status_code == 403
            print("[OK] Non-Premium omits admin_gudang from /roles & blocks creation")

            # 3. Non-Premium blocked from /api/v1/inventory/*
            r_inv_block = client.get("/api/v1/inventory/eoq-rop", headers=owner_headers)
            assert r_inv_block.status_code == 403
            assert r_inv_block.json()["detail"]["code"] == "FEATURE_LOCKED_PREMIUM"
            print("[OK] Non-Premium blocked from /inventory/* (403 FEATURE_LOCKED_PREMIUM)")

            # 4. Upgrade to Premium -> now /roles includes admin_gudang
            r_up = client.post(
                "/api/v1/subscriptions/upgrade",
                json={"target_plan_code": "premium", "payment_method": "bank_transfer", "auto_activate": True},
                headers=owner_headers,
            )
            assert r_up.status_code == 200 and r_up.json()["plan_code"] == "premium"

            r_roles_prem = client.get("/api/v1/roles", headers=owner_headers)
            assert "admin_gudang" in [role["code"] for role in r_roles_prem.json()]

            # Create Kasir & Admin Gudang
            kasir_email = f"kasir2_{suffix}@kioshub-test.id"
            gudang_email = f"gudang2_{suffix}@kioshub-test.id"
            r_k = client.post(
                "/api/v1/users",
                json={
                    "username": f"kasir2_{suffix}",
                    "email": kasir_email,
                    "full_name": "Sari Kasir",
                    "password": "password123",
                    "role_code": "kasir",
                },
                headers=owner_headers,
            )
            assert r_k.status_code == 201
            r_g = client.post(
                "/api/v1/users",
                json={
                    "username": f"gudang2_{suffix}",
                    "email": gudang_email,
                    "full_name": "Budi Gudang",
                    "password": "password123",
                    "role_code": "admin_gudang",
                },
                headers=owner_headers,
            )
            assert r_g.status_code == 201
            print("[OK] Upgraded to Premium, created Kasir & Admin Gudang")

            # Login as Kasir & Admin Gudang -> verify login succeeds and Audit Log is blocked (403)
            kasir_token = client.post(
                "/api/v1/auth/login", json={"identifier": kasir_email, "password": "password123"}
            ).json()["tokens"]["access_token"]
            kasir_headers = {"Authorization": f"Bearer {kasir_token}"}

            gudang_token = client.post(
                "/api/v1/auth/login", json={"identifier": gudang_email, "password": "password123"}
            ).json()["tokens"]["access_token"]
            gudang_headers = {"Authorization": f"Bearer {gudang_token}"}

            assert client.get("/api/v1/audit-logs", headers=kasir_headers).status_code == 403
            assert client.get("/api/v1/audit-logs", headers=gudang_headers).status_code == 403
            assert client.get("/api/v1/audit-logs", headers=owner_headers).status_code == 200
            print("[OK] Audit Log access restricted strictly to Owner/SuperAdmin (403 for Kasir/Gudang)")

            # 5. Admin Gudang adds Supplier, Product, configures EOQ/ROP & performs Opname
            r_sup = client.post(
                "/api/v1/inventory/suppliers",
                json={
                    "supplier_name": "Agen Sembako Maju",
                    "contact_person": "Hendra",
                    "phone": "081211112222",
                    "default_lead_time_days": 3,
                },
                headers=gudang_headers,
            )
            assert r_sup.status_code == 201, r_sup.text
            supplier_id = r_sup.json()["id"]

            r_prod = client.post(
                "/api/v1/products",
                json={
                    "product_name": "Minyak Goreng 2L",
                    "unit": "pouch",
                    "cost_price": 30000,
                    "selling_price": 36000,
                    "current_stock": 20,
                },
                headers=gudang_headers,
            )
            assert r_prod.status_code == 201
            product_id = r_prod.json()["id"]

            # Stock Opname: 20 -> 15
            r_op = client.post(
                "/api/v1/inventory/stock-opname",
                json={"product_id": product_id, "actual_stock": 15, "notes": "Opname awal"},
                headers=gudang_headers,
            )
            assert r_op.status_code == 201 and r_op.json()["qty_delta"] == -5

            # Configure EOQ/ROP (manual demand 1825/yr = 5/day, lead=3 -> ROP = 5*3 + 2 = 17, EOQ > 0)
            r_cfg = client.put(
                f"/api/v1/inventory/eoq-rop/{product_id}",
                json={
                    "preferred_supplier_id": supplier_id,
                    "calc_mode": "manual",
                    "ordering_cost": 25000,
                    "holding_cost_rate": 0.2,
                    "manual_annual_demand": 1825,
                    "lead_time_days": 3,
                    "safety_stock": 2,
                },
                headers=gudang_headers,
            )
            assert r_cfg.status_code == 200
            cfg_data = r_cfg.json()
            assert cfg_data["rop_level"] == 17 and cfg_data["eoq_qty"] > 0
            print(f"[OK] EOQ/ROP configured (EOQ={cfg_data['eoq_qty']}, ROP={cfg_data['rop_level']})")

            # 6. Kasir sells 3 units (15 -> 12 <= ROP 17) -> creates sale_out movement & ROP alert
            r_tx = client.post(
                "/api/v1/pos/transactions",
                json={
                    "items": [{"product_id": product_id, "qty": 3, "discount_amount": 0}],
                    "discount_amount": 0,
                    "tax_amount": 0,
                    "payment_method": "qris",
                    "amount_paid": 108000,
                },
                headers=kasir_headers,
            )
            assert r_tx.status_code == 201, r_tx.text
            if r_tx.json().get("receipt_object_key"):
                minio_keys_to_clean.append(r_tx.json()["receipt_object_key"])

            r_alerts = client.get("/api/v1/inventory/alerts", headers=gudang_headers)
            assert r_alerts.status_code == 200 and len(r_alerts.json()) >= 1
            alert = r_alerts.json()[0]
            assert alert["product_id"] == product_id and alert["status"] == "open"
            print("[OK] POS checkout triggered sale_out & ROP stock alert")

            # 7. 1-Click Create Draft PO from Alert -> Order -> Receive -> Alert resolved & stock restored
            r_po = client.post(
                f"/api/v1/inventory/alerts/{alert['id']}/create-po",
                json={"submit_immediately": False},
                headers=gudang_headers,
            )
            assert r_po.status_code == 201
            po_id = r_po.json()["id"]
            ordered_qty = r_po.json()["items"][0]["ordered_qty"]

            r_ord = client.post(f"/api/v1/inventory/purchase-orders/{po_id}/order", headers=gudang_headers)
            assert r_ord.status_code == 200 and r_ord.json()["status"] == "ordered"

            r_rec = client.post(
                f"/api/v1/inventory/purchase-orders/{po_id}/receive",
                json={"items": []},
                headers=gudang_headers,
            )
            assert r_rec.status_code == 200 and r_rec.json()["status"] == "received"

            # Verify stock = 12 + ordered_qty and open alerts == 0
            r_prods = client.get("/api/v1/products", headers=gudang_headers)
            assert r_prods.json()[0]["current_stock"] == 12 + ordered_qty
            r_alerts_after = client.get("/api/v1/inventory/alerts", headers=gudang_headers)
            assert len(r_alerts_after.json()) == 0

            # Verify purchase_in in stock-movements
            r_mvs = client.get("/api/v1/inventory/stock-movements", headers=gudang_headers)
            mv_types = {m["movement_type"] for m in r_mvs.json()}
            assert {"initial_stock", "opname_adjustment", "sale_out", "purchase_in"}.issubset(mv_types)
            print("[OK] Full PO cycle (draft -> order -> receive -> purchase_in -> alert resolved) verified")

            # 8. Verify Audit Logs recorded Owner, Kasir, Gudang and ZERO login actions
            r_logs = client.get("/api/v1/audit-logs?limit=100", headers=owner_headers)
            assert r_logs.status_code == 200
            logs = r_logs.json()["items"]
            actions = {l["action"] for l in logs}
            roles_seen = {l["actor_role"] for l in logs}
            assert "auth.login" not in actions and "login" not in actions, f"Login must NOT be logged! {actions}"
            assert {"pos.checkout", "inventory.opname", "po.receive"}.issubset(actions)
            assert {"owner", "kasir", "admin_gudang"}.issubset(roles_seen)
            print(f"[OK] Audit Log captured {len(logs)} actions across owner/kasir/admin_gudang without login")

            # 9. Verify Premium Dashboard Summary
            r_dash = client.get("/api/v1/dashboard/summary", headers=owner_headers)
            assert r_dash.status_code == 200
            dash = r_dash.json()
            assert dash["gross_profit_month"] == 18000.0
            assert dash["inventory_asset_value"] == float((12 + ordered_qty) * 30000)
            print("[OK] Premium Dashboard gross_profit_month & inventory_asset_value verified")

            print("\nALL PHASE 2 END-TO-END CHECKS PASSED!")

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
                    print(f"[CLEANUP] Removed test tenant {created_tenant_id}")
            finally:
                db.close()


if __name__ == "__main__":
    main()
