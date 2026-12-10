from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import CurrentUserContext, require_permission
from app.models.inventory import ProductInventoryConfig, StockAlert
from app.models.pos import Product, Transaction, TransactionItem
from app.schemas.pos import (
    DailyTrendPoint,
    DashboardRopAlertPoint,
    DashboardSummaryResponse,
    LowStockProduct,
    PaymentMethodBreakdown,
    TopProductPoint,
)

router = APIRouter()

WIB = timezone(timedelta(hours=7))


@router.get("/summary", response_model=DashboardSummaryResponse)
def get_dashboard_summary(
    ctx: CurrentUserContext = Depends(require_permission("dashboard.view")),
    db: Session = Depends(get_db),
) -> DashboardSummaryResponse:
    now_wib = datetime.now(WIB)
    today_start_wib = now_wib.replace(hour=0, minute=0, second=0, microsecond=0)
    today_start_utc = today_start_wib.astimezone(timezone.utc)
    month_start_utc = today_start_wib.replace(day=1).astimezone(timezone.utc)
    seven_days_start_utc = (today_start_wib - timedelta(days=6)).astimezone(timezone.utc)

    tid = ctx.tenant.id

    today_row = db.execute(
        select(
            func.coalesce(func.sum(Transaction.total_amount), 0),
            func.count(Transaction.id),
        ).where(
            Transaction.tenant_id == tid,
            Transaction.status == "paid",
            Transaction.transacted_at >= today_start_utc,
        )
    ).one()
    today_revenue = float(today_row[0] or 0)
    today_tx_count = int(today_row[1] or 0)

    today_items_sold = int(
        db.execute(
            select(func.coalesce(func.sum(TransactionItem.qty), 0))
            .join(Transaction, TransactionItem.transaction_id == Transaction.id)
            .where(
                Transaction.tenant_id == tid,
                Transaction.status == "paid",
                Transaction.transacted_at >= today_start_utc,
            )
        ).scalar_one()
        or 0
    )

    month_row = db.execute(
        select(
            func.coalesce(func.sum(Transaction.total_amount), 0),
            func.count(Transaction.id),
        ).where(
            Transaction.tenant_id == tid,
            Transaction.status == "paid",
            Transaction.transacted_at >= month_start_utc,
        )
    ).one()
    month_revenue = float(month_row[0] or 0)
    month_tx_count = int(month_row[1] or 0)

    is_premium = ctx.plan.code == "premium"
    gross_profit_month: float | None = None
    inventory_asset_value: float | None = None
    open_rop_alerts_count = 0
    rop_alerts: list[DashboardRopAlertPoint] = []

    if is_premium:
        gp = db.execute(
            select(
                func.coalesce(
                    func.sum(
                        TransactionItem.line_total
                        - (TransactionItem.cost_price_snapshot * TransactionItem.qty)
                    ),
                    0,
                )
            )
            .join(Transaction, TransactionItem.transaction_id == Transaction.id)
            .where(
                Transaction.tenant_id == tid,
                Transaction.status == "paid",
                Transaction.transacted_at >= month_start_utc,
            )
        ).scalar_one()
        gross_profit_month = float(gp or 0)

        asset_val = db.execute(
            select(func.coalesce(func.sum(Product.current_stock * Product.cost_price), 0)).where(
                Product.tenant_id == tid,
                Product.deleted_at.is_(None),
            )
        ).scalar_one()
        inventory_asset_value = float(asset_val or 0)

        open_rop_alerts_count = int(
            db.execute(
                select(func.count(StockAlert.id)).where(
                    StockAlert.tenant_id == tid,
                    StockAlert.status.in_(["open", "ordered"]),
                )
            ).scalar_one()
            or 0
        )

        alert_rows = db.execute(
            select(StockAlert, Product, ProductInventoryConfig)
            .join(Product, StockAlert.product_id == Product.id)
            .outerjoin(ProductInventoryConfig, ProductInventoryConfig.product_id == Product.id)
            .where(
                StockAlert.tenant_id == tid,
                StockAlert.status.in_(["open", "ordered"]),
            )
            .order_by(StockAlert.triggered_at.desc())
            .limit(8)
        ).all()
        rop_alerts = [
            DashboardRopAlertPoint(
                alert_id=a.id,
                product_id=p.id,
                product_name=p.product_name,
                unit=p.unit,
                current_stock=p.current_stock,
                rop_level=cfg.rop_level if cfg else a.rop_at_trigger,
                recommended_eoq=a.recommended_eoq,
                alert_type=a.alert_type,
                status=a.status,
            )
            for a, p, cfg in alert_rows
        ]

    total_products = int(
        db.execute(
            select(func.count(Product.id)).where(
                Product.tenant_id == tid,
                Product.deleted_at.is_(None),
            )
        ).scalar_one()
        or 0
    )

    recent_txs = db.execute(
        select(Transaction.transacted_at, Transaction.total_amount).where(
            Transaction.tenant_id == tid,
            Transaction.status == "paid",
            Transaction.transacted_at >= seven_days_start_utc,
        )
    ).all()

    trend_map: dict[str, dict[str, float | int]] = {}
    for offset in range(6, -1, -1):
        d_str = (today_start_wib - timedelta(days=offset)).strftime("%Y-%m-%d")
        trend_map[d_str] = {"revenue": 0.0, "transactions": 0}

    for transacted_at, total_amount in recent_txs:
        d_str = transacted_at.astimezone(WIB).strftime("%Y-%m-%d")
        if d_str in trend_map:
            trend_map[d_str]["revenue"] = float(trend_map[d_str]["revenue"]) + float(total_amount)
            trend_map[d_str]["transactions"] = int(trend_map[d_str]["transactions"]) + 1

    daily_trend = [
        DailyTrendPoint(
            date=d,
            revenue=float(vals["revenue"]),
            transactions=int(vals["transactions"]),
        )
        for d, vals in trend_map.items()
    ]

    thirty_days_utc = (today_start_wib - timedelta(days=29)).astimezone(timezone.utc)
    top_rows = db.execute(
        select(
            TransactionItem.product_id,
            func.max(TransactionItem.product_name_snapshot),
            func.max(TransactionItem.unit_snapshot),
            func.coalesce(func.sum(TransactionItem.qty), 0).label("qty_sold"),
            func.coalesce(func.sum(TransactionItem.line_total), 0).label("rev"),
        )
        .join(Transaction, TransactionItem.transaction_id == Transaction.id)
        .where(
            Transaction.tenant_id == tid,
            Transaction.status == "paid",
            Transaction.transacted_at >= thirty_days_utc,
        )
        .group_by(TransactionItem.product_id)
        .order_by(func.sum(TransactionItem.qty).desc())
        .limit(5)
    ).all()

    top_products = [
        TopProductPoint(
            product_id=pid,
            product_name=pname,
            unit=unit,
            qty_sold=int(qty_sold),
            revenue=float(rev),
        )
        for pid, pname, unit, qty_sold, rev in top_rows
    ]

    pay_rows = db.execute(
        select(
            Transaction.payment_method,
            func.count(Transaction.id),
            func.coalesce(func.sum(Transaction.total_amount), 0),
        )
        .where(
            Transaction.tenant_id == tid,
            Transaction.status == "paid",
            Transaction.transacted_at >= month_start_utc,
        )
        .group_by(Transaction.payment_method)
    ).all()

    payment_breakdown = [
        PaymentMethodBreakdown(
            payment_method=pm,
            count=int(cnt),
            total=float(tot),
        )
        for pm, cnt, tot in pay_rows
    ]

    low_rows = db.execute(
        select(Product.id, Product.product_name, Product.unit, Product.current_stock)
        .where(
            Product.tenant_id == tid,
            Product.deleted_at.is_(None),
            Product.is_active.is_(True),
            Product.current_stock <= 5,
        )
        .order_by(Product.current_stock.asc())
        .limit(8)
    ).all()

    low_stock_products = [
        LowStockProduct(id=pid, product_name=pname, unit=unit, current_stock=int(stk))
        for pid, pname, unit, stk in low_rows
    ]

    return DashboardSummaryResponse(
        today_revenue=today_revenue,
        today_transactions=today_tx_count,
        today_items_sold=today_items_sold,
        today_avg_basket=(today_revenue / today_tx_count) if today_tx_count > 0 else 0.0,
        month_revenue=month_revenue,
        month_transactions=month_tx_count,
        gross_profit_month=gross_profit_month,
        inventory_asset_value=inventory_asset_value,
        open_rop_alerts_count=open_rop_alerts_count,
        rop_alerts=rop_alerts,
        total_products=total_products,
        daily_trend=daily_trend,
        top_products=top_products,
        payment_breakdown=payment_breakdown,
        low_stock_products=low_stock_products,
    )
