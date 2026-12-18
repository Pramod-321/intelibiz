import csv
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
import io
import json

from django.contrib import messages
from django.db import IntegrityError, transaction
from django.db.models import F, Q, Sum
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from analytics.ml.anomaly import run_anomaly_detection
from core.permissions import (
    log_audit,
    manager_or_owner_required,
    owner_required,
    staff_or_above_required,
)
from operations.models import FinancialEntry, Product, SaleInvoice, SaleItem, StockMovement
from operations.services import (
    adjust_stock_atomic,
    cancel_sale_invoice_atomic,
    create_sale_invoice_atomic,
    render_invoice_pdf,
)


@staff_or_above_required
def inventory_list_view(request):
    biz = request.business
    q = request.GET.get("q", "").strip()
    filter_mode = request.GET.get("filter", "all")

    products = Product.objects.filter(business=biz, is_active=True)
    if q:
        products = products.filter(Q(name__icontains=q) | Q(sku__icontains=q) | Q(category__icontains=q))
    if filter_mode == "low":
        products = products.filter(stock_quantity__lte=F("reorder_level"))

    all_active = Product.objects.filter(business=biz, is_active=True)
    total_skus = all_active.count()
    low_stock_count = all_active.filter(stock_quantity__lte=F("reorder_level")).count()
    total_valuation = sum(p.stock_value for p in all_active)

    recent_movements = (
        StockMovement.objects.filter(business=biz)
        .select_related("product", "actor")[:12]
    )

    return render(
        request,
        "operations/inventory_list.html",
        {
            "products": products,
            "q": q,
            "filter_mode": filter_mode,
            "total_skus": total_skus,
            "low_stock_count": low_stock_count,
            "total_valuation": total_valuation,
            "recent_movements": recent_movements,
            "unit_choices": Product.UNIT_CHOICES,
        },
    )


@manager_or_owner_required
@require_POST
def product_save_view(request):
    biz = request.business
    product_id = request.POST.get("product_id", "").strip()
    sku = request.POST.get("sku", "").strip().upper()
    name = request.POST.get("name", "").strip()
    category = request.POST.get("category", "General").strip() or "General"
    unit = request.POST.get("unit", "pcs")
    note = request.POST.get("note", "").strip()

    try:
        purchase_cost = Decimal(request.POST.get("purchase_cost", "0"))
        selling_price = Decimal(request.POST.get("selling_price", "0"))
        reorder_level = int(request.POST.get("reorder_level", "10"))
        tax_slab = Decimal(request.POST.get("tax_slab_percent", str(biz.default_tax_rate)))
        initial_stock = int(request.POST.get("stock_quantity", "0"))
    except (InvalidOperation, ValueError):
        messages.error(request, "Check those numbers — price, cost, or stock format looked sus.")
        return redirect("operations:inventory_list")

    if not sku or not name or purchase_cost < 0 or selling_price < 0:
        messages.error(request, "SKU, name, and non-negative prices are required.")
        return redirect("operations:inventory_list")

    if product_id:
        product = get_object_or_404(Product, pk=product_id, business=biz)
        old_price = product.selling_price
        old_cost = product.purchase_cost
        product.sku = sku
        product.name = name
        product.category = category
        product.unit = unit
        product.purchase_cost = purchase_cost
        product.selling_price = selling_price
        product.reorder_level = max(0, reorder_level)
        product.tax_slab_percent = max(Decimal("0.00"), tax_slab)
        try:
            product.save()
        except IntegrityError:
            messages.error(request, f"SKU '{sku}' already exists in your catalog.")
            return redirect("operations:inventory_list")

        if old_price != selling_price or old_cost != purchase_cost:
            log_audit(
                business=biz,
                actor=request.user,
                action_type="PRODUCT_PRICE_UPDATED",
                target_model="Product",
                target_id=product.id,
                summary=(
                    f"Updated {product.sku} ({product.name}) pricing: "
                    f"cost {old_cost} -> {purchase_cost}, price {old_price} -> {selling_price}"
                ),
                request=request,
            )
        messages.success(request, f"Updated SKU '{product.name}' cleanly.")
    else:
        try:
            with transaction.atomic():
                product = Product.objects.create(
                    business=biz,
                    sku=sku,
                    name=name,
                    category=category,
                    unit=unit,
                    purchase_cost=purchase_cost,
                    selling_price=selling_price,
                    stock_quantity=max(0, initial_stock),
                    reorder_level=max(0, reorder_level),
                    tax_slab_percent=max(Decimal("0.00"), tax_slab),
                )
                if initial_stock > 0:
                    StockMovement.objects.create(
                        business=biz,
                        product=product,
                        movement_type=StockMovement.TYPE_RESTOCK,
                        quantity_delta=initial_stock,
                        stock_after=initial_stock,
                        reference="INITIAL",
                        note=note or "Opening stock on SKU creation",
                        actor=request.user,
                    )
        except IntegrityError:
            messages.error(request, f"SKU '{sku}' already exists in your catalog.")
            return redirect("operations:inventory_list")
        messages.success(request, f"Dropped new SKU '{product.name}' into inventory!")

    return redirect("operations:inventory_list")


@manager_or_owner_required
@require_POST
def stock_adjust_view(request, pk):
    biz = request.business
    product = get_object_or_404(Product, pk=pk, business=biz, is_active=True)
    mode = request.POST.get("mode", "restock")
    note = request.POST.get("note", "").strip()
    try:
        qty = int(request.POST.get("quantity", "0"))
    except ValueError:
        messages.error(request, "Quantity must be a whole number.")
        return redirect("operations:inventory_list")

    try:
        if mode == "restock":
            if qty <= 0:
                raise ValueError("Restock quantity must be positive.")
            adjust_stock_atomic(
                product=product,
                actor=request.user,
                movement_type=StockMovement.TYPE_RESTOCK,
                quantity_delta=qty,
                note=note or "Supplier restock",
                reference="RESTOCK",
                request=request,
            )
            messages.success(request, f"Restocked +{qty} {product.unit} of {product.name}.")
        else:
            # Manual delta (+ or -)
            adjust_stock_atomic(
                product=product,
                actor=request.user,
                movement_type=StockMovement.TYPE_ADJUSTMENT,
                quantity_delta=qty,
                note=note or "Manual stock override",
                reference="MANUAL",
                request=request,
            )
            messages.success(request, f"Manual stock override applied ({qty:+d}) & logged to Audit Trail.")
    except ValueError as exc:
        messages.error(request, str(exc))

    return redirect("operations:inventory_list")


@manager_or_owner_required
def stock_movements_view(request):
    biz = request.business
    movements = (
        StockMovement.objects.filter(business=biz)
        .select_related("product", "actor")[:200]
    )
    return render(request, "operations/stock_movements.html", {"movements": movements})


@manager_or_owner_required
def inventory_csv_export(request):
    biz = request.business
    resp = HttpResponse(content_type="text/csv")
    resp["Content-Disposition"] = f'attachment; filename="{biz.slug}_inventory.csv"'
    writer = csv.writer(resp)
    writer.writerow(["SKU", "Name", "Category", "Unit", "Purchase Cost", "Selling Price", "Stock Qty", "Reorder Level", "Tax %"])
    for p in Product.objects.filter(business=biz, is_active=True):
        writer.writerow([p.sku, p.name, p.category, p.unit, p.purchase_cost, p.selling_price, p.stock_quantity, p.reorder_level, p.tax_slab_percent])
    return resp


@manager_or_owner_required
@require_POST
def inventory_csv_import(request):
    biz = request.business
    upload = request.FILES.get("csv_file")
    if not upload:
        messages.error(request, "Attach a CSV file first.")
        return redirect("operations:inventory_list")

    try:
        decoded = upload.read().decode("utf-8-sig")
        reader = csv.DictReader(io.StringIO(decoded))
        created_cnt, updated_cnt = 0, 0
        with transaction.atomic():
            for row in reader:
                sku = (row.get("SKU") or row.get("sku") or "").strip().upper()
                name = (row.get("Name") or row.get("name") or "").strip()
                if not sku or not name:
                    continue
                defaults = {
                    "name": name,
                    "category": (row.get("Category") or row.get("category") or "General").strip(),
                    "unit": (row.get("Unit") or row.get("unit") or "pcs").strip()[:16],
                    "purchase_cost": Decimal(str(row.get("Purchase Cost") or row.get("purchase_cost") or "0")),
                    "selling_price": Decimal(str(row.get("Selling Price") or row.get("selling_price") or "0")),
                    "stock_quantity": max(0, int(row.get("Stock Qty") or row.get("stock_quantity") or 0)),
                    "reorder_level": max(0, int(row.get("Reorder Level") or row.get("reorder_level") or 10)),
                    "tax_slab_percent": Decimal(str(row.get("Tax %") or row.get("tax_slab_percent") or biz.default_tax_rate)),
                }
                obj, created = Product.objects.update_or_create(business=biz, sku=sku, defaults=defaults)
                if created:
                    created_cnt += 1
                else:
                    updated_cnt += 1
        messages.success(request, f"CSV import slapped: {created_cnt} new SKUs added, {updated_cnt} updated.")
    except Exception as exc:
        messages.error(request, f"CSV parse failed: {exc}")
    return redirect("operations:inventory_list")


@staff_or_above_required
def invoice_list_view(request):
    biz = request.business
    status_filter = request.GET.get("status", "ALL")
    q = request.GET.get("q", "").strip()

    invoices = SaleInvoice.objects.filter(business=biz).select_related("created_by")
    if status_filter in (SaleInvoice.STATUS_COMPLETED, SaleInvoice.STATUS_CANCELLED):
        invoices = invoices.filter(status=status_filter)
    if q:
        invoices = invoices.filter(
            Q(invoice_number__icontains=q) | Q(customer_name__icontains=q) | Q(customer_phone__icontains=q)
        )

    completed_total = (
        SaleInvoice.objects.filter(business=biz, status=SaleInvoice.STATUS_COMPLETED)
        .aggregate(s=Sum("grand_total"))["s"]
        or Decimal("0.00")
    )

    return render(
        request,
        "operations/invoice_list.html",
        {
            "invoices": invoices[:150],
            "status_filter": status_filter,
            "q": q,
            "completed_total": completed_total,
        },
    )


@staff_or_above_required
def pos_create_invoice_view(request):
    biz = request.business
    products = Product.objects.filter(business=biz, is_active=True).order_by("name")

    if request.method == "POST":
        customer_name = request.POST.get("customer_name", "Walk-in Customer")
        customer_phone = request.POST.get("customer_phone", "")
        payment_method = request.POST.get("payment_method", "UPI")
        notes = request.POST.get("notes", "")
        items_json = request.POST.get("items_json", "[]")

        try:
            discount_pct = Decimal(request.POST.get("discount_percent", "0") or "0")
            tax_pct = Decimal(request.POST.get("tax_percent", str(biz.default_tax_rate)) or str(biz.default_tax_rate))
            items_payload = json.loads(items_json)
        except Exception:
            messages.error(request, "Invalid line-item payload — check quantities and numbers.")
            return redirect("operations:pos_create")

        try:
            invoice, low_alerts = create_sale_invoice_atomic(
                business=biz,
                actor=request.user,
                customer_name=customer_name,
                customer_phone=customer_phone,
                items_payload=items_payload,
                discount_percent=discount_pct,
                tax_percent=tax_pct,
                payment_method=payment_method,
                notes=notes,
            )
            messages.success(
                request,
                f"Invoice {invoice.invoice_number} locked in atomically! Bag secured: {biz.currency_symbol}{invoice.grand_total:,.2f}.",
            )
            if low_alerts:
                names = ", ".join(f"{p.name} ({p.stock_quantity} left)" for p in low_alerts)
                messages.warning(request, f"Low-stock alert triggered: {names}")
            return redirect("operations:invoice_detail", pk=invoice.pk)
        except ValueError as exc:
            messages.error(request, str(exc))

    products_json = json.dumps(
        [
            {
                "id": p.id,
                "sku": p.sku,
                "name": p.name,
                "unit": p.unit,
                "price": float(p.selling_price),
                "stock": p.stock_quantity,
                "reorder": p.reorder_level,
            }
            for p in products
        ]
    )

    return render(
        request,
        "operations/pos_create.html",
        {
            "products": products,
            "products_json": products_json,
            "payment_choices": SaleInvoice.PAYMENT_CHOICES,
        },
    )


@staff_or_above_required
def invoice_detail_view(request, pk):
    biz = request.business
    invoice = get_object_or_404(
        SaleInvoice.objects.select_related("created_by", "cancelled_by").prefetch_related("items"),
        pk=pk,
        business=biz,
    )
    return render(request, "operations/invoice_detail.html", {"invoice": invoice})


@staff_or_above_required
def invoice_pdf_view(request, pk):
    biz = request.business
    invoice = get_object_or_404(
        SaleInvoice.objects.select_related("business", "created_by").prefetch_related("items"),
        pk=pk,
        business=biz,
    )
    pdf_bytes = render_invoice_pdf(invoice)
    resp = HttpResponse(pdf_bytes, content_type="application/pdf")
    resp["Content-Disposition"] = f'attachment; filename="{invoice.invoice_number}.pdf"'
    return resp


@manager_or_owner_required
@require_POST
def invoice_cancel_view(request, pk):
    biz = request.business
    invoice = get_object_or_404(SaleInvoice, pk=pk, business=biz)
    reason = request.POST.get("reason", "").strip()
    try:
        cancel_sale_invoice_atomic(invoice=invoice, actor=request.user, reason=reason, request=request)
        messages.success(
            request,
            f"Invoice {invoice.invoice_number} cancelled — inventory quantities restored & audit trail logged.",
        )
    except ValueError as exc:
        messages.error(request, str(exc))
    return redirect("operations:invoice_detail", pk=invoice.pk)


@manager_or_owner_required
def sales_csv_export(request):
    biz = request.business
    resp = HttpResponse(content_type="text/csv")
    resp["Content-Disposition"] = f'attachment; filename="{biz.slug}_sales_ledger.csv"'
    writer = csv.writer(resp)
    writer.writerow(["Invoice #", "Date", "Customer", "Status", "Payment", "Subtotal", "Discount", "Tax", "Grand Total"])
    for inv in SaleInvoice.objects.filter(business=biz).order_by("-invoice_date"):
        writer.writerow([
            inv.invoice_number,
            timezone.localtime(inv.invoice_date).strftime("%Y-%m-%d %H:%M"),
            inv.customer_name,
            inv.status,
            inv.payment_method,
            inv.subtotal,
            inv.discount_amount,
            inv.tax_amount,
            inv.grand_total,
        ])
    return resp


@manager_or_owner_required
def ledger_list_view(request):
    biz = request.business
    today = timezone.localdate()

    if request.method == "POST":
        entry_type = request.POST.get("entry_type", FinancialEntry.TYPE_EXPENSE)
        category = request.POST.get("category", "Other").strip()
        title = request.POST.get("title", "").strip()
        payment_method = request.POST.get("payment_method", "UPI")
        reference_note = request.POST.get("reference_note", "").strip()
        date_str = request.POST.get("entry_date", str(today))
        try:
            amount = Decimal(request.POST.get("amount", "0"))
            entry_date = date.fromisoformat(date_str)
        except Exception:
            messages.error(request, "Invalid amount or date.")
            return redirect("operations:ledger_list")

        if not title or amount <= 0:
            messages.error(request, "Title and positive amount are required.")
            return redirect("operations:ledger_list")

        ts = timezone.now()
        if entry_date != today:
            ts = timezone.make_aware(timezone.datetime.combine(entry_date, timezone.localtime().time()))

        entry = FinancialEntry.objects.create(
            business=biz,
            entry_type=entry_type,
            category=category,
            title=title,
            amount=amount,
            entry_date=entry_date,
            entry_timestamp=ts,
            payment_method=payment_method,
            reference_note=reference_note,
            created_by=request.user,
        )
        # Re-run anomaly detector immediately when new financial entries arrive
        run_anomaly_detection(biz)
        messages.success(request, f"Logged {entry.get_entry_type_display()}: {entry.title} ({biz.currency_symbol}{entry.amount:,.2f}).")
        return redirect("operations:ledger_list")

    period = request.GET.get("period", "30d")
    start_str = request.GET.get("start", "")
    end_str = request.GET.get("end", "")
    type_filter = request.GET.get("type", "ALL")

    if start_str and end_str:
        try:
            start_date = date.fromisoformat(start_str)
            end_date = date.fromisoformat(end_str)
            period = "custom"
        except ValueError:
            start_date, end_date = today - timedelta(days=30), today
    elif period == "month":
        start_date, end_date = today.replace(day=1), today
    elif period == "90d":
        start_date, end_date = today - timedelta(days=90), today
    elif period == "all":
        start_date, end_date = date(2000, 1, 1), today + timedelta(days=1)
    else:
        start_date, end_date = today - timedelta(days=30), today

    entries = FinancialEntry.objects.filter(
        business=biz, entry_date__gte=start_date, entry_date__lte=end_date
    )
    if type_filter in (FinancialEntry.TYPE_EXPENSE, FinancialEntry.TYPE_INCOME):
        entries = entries.filter(entry_type=type_filter)

    inv_qs = SaleInvoice.objects.filter(
        business=biz,
        status=SaleInvoice.STATUS_COMPLETED,
        invoice_date__date__gte=start_date,
        invoice_date__date__lte=end_date,
    )
    sales_rev = inv_qs.aggregate(s=Sum("grand_total"))["s"] or Decimal("0.00")
    total_tax_collected = inv_qs.aggregate(t=Sum("tax_amount"))["t"] or Decimal("0.00")
    taxable_sales = inv_qs.aggregate(sub=Sum("subtotal"))["sub"] or Decimal("0.00")

    misc_income = (
        FinancialEntry.objects.filter(
            business=biz, entry_type=FinancialEntry.TYPE_INCOME, entry_date__gte=start_date, entry_date__lte=end_date
        ).aggregate(s=Sum("amount"))["s"]
        or Decimal("0.00")
    )
    total_expenses = (
        FinancialEntry.objects.filter(
            business=biz, entry_type=FinancialEntry.TYPE_EXPENSE, entry_date__gte=start_date, entry_date__lte=end_date
        ).aggregate(s=Sum("amount"))["s"]
        or Decimal("0.00")
    )
    total_revenue = sales_rev + misc_income
    net_profit = total_revenue - total_expenses

    exp_breakdown = list(
        FinancialEntry.objects.filter(
            business=biz, entry_type=FinancialEntry.TYPE_EXPENSE, entry_date__gte=start_date, entry_date__lte=end_date
        )
        .values("category")
        .annotate(total=Sum("amount"))
        .order_by("-total")
    )

    return render(
        request,
        "operations/ledger_list.html",
        {
            "entries": entries[:150],
            "period": period,
            "start_date": start_date.isoformat(),
            "end_date": end_date.isoformat(),
            "type_filter": type_filter,
            "sales_rev": sales_rev,
            "misc_income": misc_income,
            "total_revenue": total_revenue,
            "total_expenses": total_expenses,
            "net_profit": net_profit,
            "total_tax_collected": total_tax_collected,
            "taxable_sales": taxable_sales,
            "exp_breakdown": exp_breakdown,
            "expense_categories": FinancialEntry.EXPENSE_CATEGORIES,
            "income_categories": FinancialEntry.INCOME_CATEGORIES,
            "today_iso": today.isoformat(),
        },
    )


@owner_required
@require_POST
def ledger_delete_view(request, pk):
    biz = request.business
    entry = get_object_or_404(FinancialEntry, pk=pk, business=biz)
    summary = f"Deleted {entry.entry_type} entry '{entry.title}' ({biz.currency_symbol}{entry.amount})"
    entry.delete()
    log_audit(
        business=biz,
        actor=request.user,
        action_type="LEDGER_ENTRY_DELETED",
        target_model="FinancialEntry",
        target_id=pk,
        summary=summary,
        request=request,
    )
    messages.success(request, "Entry deleted & logged in the Audit Trail.")
    return redirect("operations:ledger_list")


@manager_or_owner_required
def ledger_csv_export(request):
    biz = request.business
    resp = HttpResponse(content_type="text/csv")
    resp["Content-Disposition"] = f'attachment; filename="{biz.slug}_financial_ledger.csv"'
    writer = csv.writer(resp)
    writer.writerow(["Date", "Type", "Category", "Title", "Amount", "Payment Method", "Reference"])
    for e in FinancialEntry.objects.filter(business=biz):
        writer.writerow([e.entry_date, e.entry_type, e.category, e.title, e.amount, e.payment_method, e.reference_note])
    return resp
