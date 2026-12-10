import io
from datetime import datetime, timedelta, timezone

from reportlab.lib.units import mm
from reportlab.pdfgen import canvas

from app.core.minio_client import minio_storage
from app.models.auth import Tenant
from app.models.pos import Transaction, TransactionItem

WIB = timezone(timedelta(hours=7))


def _format_idr(value: float | int) -> str:
    return f"Rp {int(round(float(value))):,}".replace(",", ".")


def generate_receipt_pdf_bytes(
    tenant: Tenant,
    tx: Transaction,
    items: list[TransactionItem],
    cashier_name: str,
) -> bytes:
    """Render an 80mm thermal-style receipt PDF in memory using ReportLab."""
    width = 80 * mm
    estimated_lines = 18 + len(items) * 2
    height = max(125 * mm, (estimated_lines * 5.2 + 25) * mm)

    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(width, height))
    y = height - 8 * mm
    left = 5 * mm
    right = width - 5 * mm

    def draw_center(text: str, font: str = "Helvetica-Bold", size: int = 9, step: float = 4.5) -> None:
        nonlocal y
        c.setFont(font, size)
        c.drawCentredString(width / 2, y, text[:44])
        y -= step * mm

    def draw_lr(left_txt: str, right_txt: str, font: str = "Helvetica", size: int = 8, step: float = 4.2) -> None:
        nonlocal y
        c.setFont(font, size)
        c.drawString(left, y, left_txt[:26])
        c.drawRightString(right, y, right_txt[:18])
        y -= step * mm

    def draw_divider() -> None:
        nonlocal y
        c.setFont("Courier", 8)
        c.drawString(left, y, "-" * 38)
        y -= 4.0 * mm

    draw_center(tenant.tenant_name.upper(), "Helvetica-Bold", 11, 5.0)
    if tenant.address:
        draw_center(tenant.address[:42], "Helvetica", 7.5, 3.8)
    if tenant.phone:
        draw_center(f"Telp: {tenant.phone}", "Helvetica", 7.5, 4.0)

    draw_divider()

    tx_time = tx.transacted_at.astimezone(WIB).strftime("%d/%m/%Y %H:%M WIB")
    draw_lr("No. Struk", tx.invoice_number, size=7.5)
    draw_lr("Tanggal", tx_time, size=7.5)
    draw_lr("Kasir", cashier_name, size=7.5)

    draw_divider()

    for item in items:
        c.setFont("Helvetica-Bold", 8)
        c.drawString(left, y, item.product_name_snapshot[:38])
        y -= 3.8 * mm
        qty_price = f"  {item.qty} {item.unit_snapshot} x {_format_idr(item.unit_price)}"
        draw_lr(qty_price, _format_idr(item.line_total), size=7.8, step=4.0)

    draw_divider()

    draw_lr("Subtotal", _format_idr(tx.subtotal), size=8)
    if float(tx.discount_amount) > 0:
        draw_lr("Diskon", f"-{_format_idr(tx.discount_amount)}", size=8)
    if float(tx.tax_amount) > 0:
        draw_lr("Pajak", _format_idr(tx.tax_amount), size=8)

    draw_lr("TOTAL", _format_idr(tx.total_amount), font="Helvetica-Bold", size=9.5, step=4.8)
    draw_lr(f"Bayar ({tx.payment_method.upper()})", _format_idr(tx.amount_paid), size=8)
    draw_lr("Kembalian", _format_idr(tx.change_amount), size=8)

    draw_divider()

    footer = tenant.receipt_footer or "Terima kasih sudah berbelanja"
    draw_center(footer, "Helvetica-Oblique", 8, 4.2)
    draw_center("Powered by Kasirin", "Helvetica", 6.8, 3.5)

    c.showPage()
    c.save()
    return buf.getvalue()


def store_receipt_pdf_to_minio(
    tenant: Tenant,
    tx: Transaction,
    items: list[TransactionItem],
    cashier_name: str,
) -> str:
    """Render receipt PDF and upload to MinIO under {tenant_id}/receipts/{yyyy}/{mm}/{invoice}.pdf."""
    dt = tx.transacted_at.astimezone(WIB)
    object_key = f"{tenant.id}/receipts/{dt:%Y}/{dt:%m}/{tx.invoice_number}.pdf"
    pdf_bytes = generate_receipt_pdf_bytes(tenant, tx, items, cashier_name)
    minio_storage.upload_bytes(object_key, pdf_bytes, content_type="application/pdf")
    return object_key
