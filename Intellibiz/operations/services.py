from decimal import Decimal, ROUND_HALF_UP
from io import BytesIO

from django.db import transaction
from django.utils import timezone
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from core.permissions import log_audit
from operations.models import Product, SaleInvoice, SaleItem, StockMovement


def _q2(val: Decimal) -> Decimal:
    return val.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def generate_invoice_number(business, dt=None) -> str:
    dt = dt or timezone.localtime()
    prefix = f"INV-{dt:%Y%m}-"
    last = (
        SaleInvoice.objects.filter(business=business, invoice_number__startswith=prefix)
        .order_by("-invoice_number")
        .values_list("invoice_number", flat=True)
        .first()
    )
    seq = 1
    if last:
        try:
            seq = int(last.split("-")[-1]) + 1
        except (ValueError, IndexError):
            seq = SaleInvoice.objects.filter(business=business).count() + 1
    candidate = f"{prefix}{seq:04d}"
    while SaleInvoice.objects.filter(business=business, invoice_number=candidate).exists():
        seq += 1
        candidate = f"{prefix}{seq:04d}"
    return candidate


def create_sale_invoice_atomic(
    *,
    business,
    actor,
    customer_name: str,
    customer_phone: str,
    items_payload: list[dict],
    discount_percent: Decimal = Decimal("0.00"),
    tax_percent: Decimal | None = None,
    payment_method: str = "UPI",
    notes: str = "",
    invoice_date=None,
):
    """
    Atomically validates inventory, creates SaleInvoice + SaleItems,
    deducts stock quantities, and records StockMovement ledger entries.
    """
    if not items_payload:
        raise ValueError("Add at least one item before locking in the invoice, bestie.")

    merged: dict[int, int] = {}
    for row in items_payload:
        pid = int(row["product_id"])
        qty = int(row["quantity"])
        if qty <= 0:
            raise ValueError("Quantity has to be at least 1 — no zero or negative vibes.")
        merged[pid] = merged.get(pid, 0) + qty

    discount_percent = max(Decimal("0.00"), min(Decimal("100.00"), Decimal(discount_percent)))
    if tax_percent is None:
        tax_percent = business.default_tax_rate
    tax_percent = max(Decimal("0.00"), min(Decimal("100.00"), Decimal(tax_percent)))
    inv_dt = invoice_date or timezone.now()

    with transaction.atomic():
        products_qs = Product.objects.select_for_update().filter(
            business=business, id__in=list(merged.keys()), is_active=True
        )
        product_map = {p.id: p for p in products_qs}

        if len(product_map) != len(merged):
            raise ValueError("One or more selected SKUs don't exist in your workspace.")

        subtotal = Decimal("0.00")
        line_entries = []
        low_stock_alerts = []

        for pid, qty in merged.items():
            product = product_map[pid]
            if product.stock_quantity < qty:
                raise ValueError(
                    f"Out of pocket! Only {product.stock_quantity} {product.unit} left for '{product.name}' (tried to bill {qty})."
                )
            line_total = _q2(product.selling_price * Decimal(qty))
            subtotal += line_total
            line_entries.append((product, qty, line_total))

        subtotal = _q2(subtotal)
        discount_amount = _q2(subtotal * (discount_percent / Decimal("100")))
        taxable_amount = max(Decimal("0.00"), subtotal - discount_amount)
        tax_amount = _q2(taxable_amount * (tax_percent / Decimal("100")))
        grand_total = _q2(taxable_amount + tax_amount)

        invoice_number = generate_invoice_number(business, inv_dt)
        invoice = SaleInvoice.objects.create(
            business=business,
            invoice_number=invoice_number,
            customer_name=(customer_name or "Walk-in Customer").strip(),
            customer_phone=(customer_phone or "").strip(),
            subtotal=subtotal,
            discount_percent=discount_percent,
            discount_amount=discount_amount,
            tax_percent=tax_percent,
            tax_amount=tax_amount,
            grand_total=grand_total,
            payment_method=payment_method,
            status=SaleInvoice.STATUS_COMPLETED,
            notes=notes.strip(),
            created_by=actor,
            invoice_date=inv_dt,
        )

        for product, qty, line_total in line_entries:
            SaleItem.objects.create(
                invoice=invoice,
                product=product,
                product_name_snapshot=product.name,
                sku_snapshot=product.sku,
                quantity=qty,
                unit_price=product.selling_price,
                purchase_cost_snapshot=product.purchase_cost,
                line_total=line_total,
            )
            product.stock_quantity -= qty
            product.save(update_fields=["stock_quantity", "updated_at"])

            StockMovement.objects.create(
                business=business,
                product=product,
                movement_type=StockMovement.TYPE_SALE,
                quantity_delta=-qty,
                stock_after=product.stock_quantity,
                reference=invoice.invoice_number,
                note=f"Billed to {invoice.customer_name}",
                actor=actor,
                created_at=inv_dt,
            )

            if product.is_low_stock:
                low_stock_alerts.append(product)

    return invoice, low_stock_alerts


def cancel_sale_invoice_atomic(*, invoice: SaleInvoice, actor, reason: str, request=None):
    """Cancel a completed invoice, restore product stock, and log an immutable audit entry."""
    with transaction.atomic():
        locked_inv = SaleInvoice.objects.select_for_update().get(pk=invoice.pk, business=invoice.business)
        if locked_inv.status == SaleInvoice.STATUS_CANCELLED:
            raise ValueError("This invoice is already cancelled.")

        items = list(locked_inv.items.select_related("product"))
        product_ids = [it.product_id for it in items if it.product_id]
        locked_products = {
            p.id: p
            for p in Product.objects.select_for_update().filter(
                business=locked_inv.business, id__in=product_ids
            )
        }

        for item in items:
            product = locked_products.get(item.product_id)
            if product:
                product.stock_quantity += item.quantity
                product.save(update_fields=["stock_quantity", "updated_at"])
                StockMovement.objects.create(
                    business=locked_inv.business,
                    product=product,
                    movement_type=StockMovement.TYPE_CANCEL_RETURN,
                    quantity_delta=item.quantity,
                    stock_after=product.stock_quantity,
                    reference=locked_inv.invoice_number,
                    note=f"Invoice cancelled: {reason or 'No reason specified'}",
                    actor=actor,
                )

        locked_inv.status = SaleInvoice.STATUS_CANCELLED
        locked_inv.cancelled_by = actor
        locked_inv.cancel_reason = (reason or "Cancelled by manager/owner")[:255]
        locked_inv.save(update_fields=["status", "cancelled_by", "cancel_reason"])

        log_audit(
            business=locked_inv.business,
            actor=actor,
            action_type="INVOICE_CANCELLED",
            target_model="SaleInvoice",
            target_id=locked_inv.id,
            summary=f"Cancelled {locked_inv.invoice_number} ({locked_inv.business.currency_symbol}{locked_inv.grand_total}) — Reason: {locked_inv.cancel_reason}",
            metadata={"invoice_number": locked_inv.invoice_number, "grand_total": str(locked_inv.grand_total)},
            request=request,
        )
    return locked_inv


def adjust_stock_atomic(
    *,
    product: Product,
    actor,
    movement_type: str,
    quantity_delta: int,
    note: str = "",
    reference: str = "",
    request=None,
):
    """Adjust inventory stock atomically with StockMovement ledger and AuditLog on manual overrides."""
    if quantity_delta == 0:
        raise ValueError("Stock change can't be 0.")

    with transaction.atomic():
        locked = Product.objects.select_for_update().get(pk=product.pk, business=product.business)
        new_qty = locked.stock_quantity + quantity_delta
        if new_qty < 0:
            raise ValueError(f"Stock cannot drop below 0 (current: {locked.stock_quantity}).")

        locked.stock_quantity = new_qty
        locked.save(update_fields=["stock_quantity", "updated_at"])

        movement = StockMovement.objects.create(
            business=locked.business,
            product=locked,
            movement_type=movement_type,
            quantity_delta=quantity_delta,
            stock_after=new_qty,
            reference=reference,
            note=note,
            actor=actor,
        )

        if movement_type == StockMovement.TYPE_ADJUSTMENT:
            log_audit(
                business=locked.business,
                actor=actor,
                action_type="MANUAL_STOCK_ADJUSTMENT",
                target_model="Product",
                target_id=locked.id,
                summary=f"Adjusted {locked.sku} ({locked.name}) by {quantity_delta:+d} -> {new_qty} {locked.unit}. Note: {note or 'N/A'}",
                metadata={"sku": locked.sku, "delta": quantity_delta, "stock_after": new_qty},
                request=request,
            )

    return movement


def render_invoice_pdf(invoice: SaleInvoice) -> bytes:
    """Generate a clean, print-ready PDF invoice using ReportLab."""
    buffer = BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        leftMargin=16 * mm,
        rightMargin=16 * mm,
        topMargin=16 * mm,
        bottomMargin=16 * mm,
    )
    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "BizTitle", parent=styles["Heading1"], fontSize=18, textColor=colors.HexColor("#0F172A"), spaceAfter=2
    )
    muted_style = ParagraphStyle(
        "Muted", parent=styles["Normal"], fontSize=9, textColor=colors.HexColor("#475569"), leading=13
    )
    normal_style = ParagraphStyle(
        "Body", parent=styles["Normal"], fontSize=10, textColor=colors.HexColor("#0F172A"), leading=14
    )

    biz = invoice.business
    cur = "INR " if biz.currency_symbol == "₹" else f"{biz.currency_symbol} "

    elements = []
    header_data = [
        [
            Paragraph(f"<b>{biz.name}</b>", title_style),
            Paragraph(
                f"<b>INVOICE</b><br/>{invoice.invoice_number}<br/>Status: <b>{invoice.status}</b>",
                ParagraphStyle("RightH", parent=normal_style, alignment=2),
            ),
        ],
        [
            Paragraph(
                f"{biz.get_sector_display()}<br/>"
                f"{biz.address or 'Registered MSME Workspace'}<br/>"
                f"{'Tax ID: ' + biz.tax_id if biz.tax_id else ''} {biz.phone}",
                muted_style,
            ),
            Paragraph(
                f"Date: {timezone.localtime(invoice.invoice_date):%d %b %Y, %I:%M %p}<br/>"
                f"Payment: {invoice.get_payment_method_display()}<br/>"
                f"Billed By: {invoice.created_by.friendly_name if invoice.created_by else 'Staff'}",
                ParagraphStyle("RightM", parent=muted_style, alignment=2),
            ),
        ],
    ]
    header_table = Table(header_data, colWidths=[105 * mm, 73 * mm])
    header_table.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP")]))
    elements.append(header_table)
    elements.append(Spacer(1, 8 * mm))

    elements.append(
        Paragraph(
            f"<b>Billed To:</b> {invoice.customer_name}"
            + (f" &nbsp;|&nbsp; {invoice.customer_phone}" if invoice.customer_phone else ""),
            normal_style,
        )
    )
    elements.append(Spacer(1, 5 * mm))

    rows = [["#", "Item / SKU", "Qty", "Unit Price", "Line Total"]]
    for idx, item in enumerate(invoice.items.all(), start=1):
        rows.append(
            [
                str(idx),
                f"{item.product_name_snapshot} ({item.sku_snapshot})",
                str(item.quantity),
                f"{cur}{item.unit_price:,.2f}",
                f"{cur}{item.line_total:,.2f}",
            ]
        )

    item_table = Table(rows, colWidths=[10 * mm, 88 * mm, 18 * mm, 30 * mm, 32 * mm])
    item_table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0F172A")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, -1), 9.5),
                ("ALIGN", (2, 0), (-1, -1), "RIGHT"),
                ("ALIGN", (0, 0), (0, -1), "CENTER"),
                ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#CBD5E1")),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F8FAFC")]),
                ("TOPPADDING", (0, 0), (-1, -1), 6),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
            ]
        )
    )
    elements.append(item_table)
    elements.append(Spacer(1, 6 * mm))

    totals_data = [
        ["", "Subtotal", f"{cur}{invoice.subtotal:,.2f}"],
        ["", f"Discount ({invoice.discount_percent}%)", f"-{cur}{invoice.discount_amount:,.2f}"],
        ["", f"Tax ({invoice.tax_percent}%)", f"{cur}{invoice.tax_amount:,.2f}"],
        ["", "Grand Total", f"{cur}{invoice.grand_total:,.2f}"],
    ]
    totals_table = Table(totals_data, colWidths=[96 * mm, 46 * mm, 36 * mm])
    totals_table.setStyle(
        TableStyle(
            [
                ("ALIGN", (1, 0), (-1, -1), "RIGHT"),
                ("FONTSIZE", (1, 0), (-1, -1), 10),
                ("FONTNAME", (1, -1), (-1, -1), "Helvetica-Bold"),
                ("BACKGROUND", (1, -1), (-1, -1), colors.HexColor("#ECFCCB")),
                ("LINEABOVE", (1, -1), (-1, -1), 1, colors.HexColor("#0F172A")),
                ("TOPPADDING", (0, 0), (-1, -1), 5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
            ]
        )
    )
    elements.append(totals_table)

    if invoice.notes:
        elements.append(Spacer(1, 6 * mm))
        elements.append(Paragraph(f"<b>Notes:</b> {invoice.notes}", muted_style))

    elements.append(Spacer(1, 10 * mm))
    elements.append(
        Paragraph("Generated by Intellibiz — AI-Powered Business Operations & Intelligence Platform", muted_style)
    )

    doc.build(elements)
    return buffer.getvalue()
