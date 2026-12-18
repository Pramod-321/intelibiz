from datetime import datetime, time, timedelta
from decimal import Decimal
import random

from django.db import transaction
from django.utils import timezone

from analytics.ml.anomaly import run_anomaly_detection
from analytics.ml.benchmarking import run_benchmark_pipeline
from analytics.ml.forecasting import run_forecast_pipeline
from core.models import AuditLog, Business, User
from operations.models import FinancialEntry, Product, SaleInvoice, SaleItem, StockMovement


def populate_business_demo_data(business: Business, actor: User, days: int = 90):
    """
    Populate realistic multi-month operational data (products, sales, stock movements,
    expenses, misc income, and intentional anomalies) for a business, then run ML pipelines.
    """
    rng = random.Random(42 if business.sector == Business.SECTOR_FOOD else 99)
    now = timezone.localtime()
    today = now.date()

    if business.sector == Business.SECTOR_FOOD:
        sku_catalog = [
            ("DB-ESP-01", "Single-Origin Espresso Shot", "Coffee", "cup", Decimal("38.00"), Decimal("160.00"), 180, 35),
            ("DB-OAT-02", "Oat Milk Iced Latte", "Coffee", "cup", Decimal("75.00"), Decimal("240.00"), 145, 30),
            ("DB-MAT-03", "Ceremonial Matcha Cloud", "Matcha", "cup", Decimal("95.00"), Decimal("290.00"), 18, 25),  # Low stock
            ("DB-CLD-04", "24h Cold Brew Bottle", "Bottled", "pcs", Decimal("65.00"), Decimal("210.00"), 64, 20),
            ("DB-CRO-05", "Butter Croissant", "Bakery", "pcs", Decimal("52.00"), Decimal("150.00"), 9, 15),  # Low stock
            ("DB-BRW-06", "Fudge Brownie Box", "Bakery", "box", Decimal("140.00"), Decimal("360.00"), 34, 10),
            ("DB-CHAI-07", "Spiced Chai Concentrate", "Tea", "cup", Decimal("42.00"), Decimal("145.00"), 88, 20),
            ("DB-TUM-08", "Drip & Brew Steel Tumbler", "Merch", "pcs", Decimal("340.00"), Decimal("850.00"), 6, 8),  # Low stock
        ]
        exp_scale = 1.0
    elif business.sector == Business.SECTOR_RETAIL:
        sku_catalog = [
            ("PX-TEE-01", "Oversized Acid-Wash Tee", "Apparel", "pcs", Decimal("11.00"), Decimal("34.00"), 72, 15),
            ("PX-HOD-02", "Heavyweight Glitch Hoodie", "Apparel", "pcs", Decimal("24.00"), Decimal("68.00"), 12, 15),  # Low
            ("PX-CAP-03", "Corduroy Dad Cap", "Accessories", "pcs", Decimal("7.50"), Decimal("24.00"), 54, 12),
            ("PX-TOT-04", "Canvas Studio Tote", "Accessories", "pcs", Decimal("5.00"), Decimal("18.00"), 41, 10),
            ("PX-STK-05", "Holographic Sticker Pack", "Print", "pack", Decimal("1.50"), Decimal("9.00"), 120, 25),
            ("PX-MUG-06", "Matte Ceramic Desk Mug", "Lifestyle", "pcs", Decimal("6.00"), Decimal("22.00"), 5, 10),  # Low
        ]
        exp_scale = 0.08
    else:
        sku_catalog = [
            ("SV-AUD-01", "Brand Vibe Audit", "Consulting", "pcs", Decimal("120.00"), Decimal("450.00"), 40, 5),
            ("SV-WEB-02", "Landing Page Sprint", "Design", "pcs", Decimal("280.00"), Decimal("950.00"), 25, 5),
            ("SV-SOC-03", "Reels Content Pack (5x)", "Social", "pack", Decimal("95.00"), Decimal("340.00"), 30, 5),
            ("SV-SEO-04", "Monthly Growth Retainer", "Marketing", "pcs", Decimal("150.00"), Decimal("600.00"), 18, 4),
        ]
        exp_scale = 0.12

    with transaction.atomic():
        products = []
        for sku, name, cat, unit, cost, price, qty, reorder in sku_catalog:
            prod, _ = Product.objects.get_or_create(
                business=business,
                sku=sku,
                defaults={
                    "name": name,
                    "category": cat,
                    "unit": unit,
                    "purchase_cost": cost,
                    "selling_price": price,
                    "stock_quantity": qty,
                    "reorder_level": reorder,
                    "tax_slab_percent": business.default_tax_rate,
                },
            )
            products.append(prod)
            if not StockMovement.objects.filter(business=business, product=prod).exists():
                StockMovement.objects.create(
                    business=business,
                    product=prod,
                    movement_type=StockMovement.TYPE_RESTOCK,
                    quantity_delta=qty + 40,
                    stock_after=qty + 40,
                    reference="INIT-SEED",
                    note="Opening stock batch",
                    actor=actor,
                    created_at=now - timedelta(days=days),
                )

        if not SaleInvoice.objects.filter(business=business).exists():
            customers = [
                "Aarav Sharma", "Riya Patel", "Kabir Nair", "Meera Joshi",
                "Walk-in Legend", "Zoya Khan", "Devansh Kulkarni", "Tara Verma",
            ]
            methods = ["UPI", "UPI", "CARD", "CASH"]
            inv_counter = 1

            for d_offset in range(days, -1, -1):
                cur_date = today - timedelta(days=d_offset)
                # Weekend boost + gradual growth trend
                is_weekend = cur_date.weekday() in (4, 5, 6)
                growth = 1.0 + (days - d_offset) / (days * 3.5)
                num_invoices = rng.randint(2, 4) if is_weekend else rng.randint(1, 3)
                if rng.random() < 0.08:
                    num_invoices = 1

                for _ in range(num_invoices):
                    hour = rng.randint(10, 21)
                    minute = rng.randint(0, 59)
                    inv_dt = timezone.make_aware(datetime.combine(cur_date, time(hour, minute)))

                    chosen = rng.sample(products, k=rng.randint(1, min(3, len(products))))
                    subtotal = Decimal("0.00")
                    items_data = []
                    for prod in chosen:
                        qty = rng.randint(1, 3)
                        if rng.random() < 0.3 * (growth - 1.0):
                            qty += 1
                        lt = (prod.selling_price * Decimal(qty)).quantize(Decimal("0.01"))
                        subtotal += lt
                        items_data.append((prod, qty, lt))

                    disc_pct = Decimal("5.00") if rng.random() < 0.2 else Decimal("0.00")
                    disc_amt = (subtotal * disc_pct / Decimal("100")).quantize(Decimal("0.01"))
                    tax_pct = business.default_tax_rate
                    tax_amt = ((subtotal - disc_amt) * tax_pct / Decimal("100")).quantize(Decimal("0.01"))
                    grand = (subtotal - disc_amt + tax_amt).quantize(Decimal("0.01"))

                    inv_no = f"INV-{cur_date:%Y%m}-{inv_counter:04d}"
                    inv_counter += 1
                    inv = SaleInvoice.objects.create(
                        business=business,
                        invoice_number=inv_no,
                        customer_name=rng.choice(customers),
                        subtotal=subtotal,
                        discount_percent=disc_pct,
                        discount_amount=disc_amt,
                        tax_percent=tax_pct,
                        tax_amount=tax_amt,
                        grand_total=grand,
                        payment_method=rng.choice(methods),
                        status=SaleInvoice.STATUS_COMPLETED,
                        created_by=actor,
                        invoice_date=inv_dt,
                    )
                    for prod, qty, lt in items_data:
                        SaleItem.objects.create(
                            invoice=inv,
                            product=prod,
                            product_name_snapshot=prod.name,
                            sku_snapshot=prod.sku,
                            quantity=qty,
                            unit_price=prod.selling_price,
                            purchase_cost_snapshot=prod.purchase_cost,
                            line_total=lt,
                        )

        if not FinancialEntry.objects.filter(business=business).exists():
            # Monthly & routine operational expenses + misc income
            for d_offset in range(days, -1, -1):
                cur_date = today - timedelta(days=d_offset)
                if cur_date.day == 1:
                    FinancialEntry.objects.create(
                        business=business,
                        entry_type=FinancialEntry.TYPE_EXPENSE,
                        category="Rent",
                        title=f"Studio / Store Rent ({cur_date:%b %Y})",
                        amount=Decimal(str(round(28000 * exp_scale, 2))),
                        entry_date=cur_date,
                        entry_timestamp=timezone.make_aware(datetime.combine(cur_date, time(10, 15))),
                        payment_method="BANK",
                        created_by=actor,
                    )
                if cur_date.day == 5:
                    FinancialEntry.objects.create(
                        business=business,
                        entry_type=FinancialEntry.TYPE_EXPENSE,
                        category="Payroll",
                        title=f"Crew Payroll ({cur_date:%b %Y})",
                        amount=Decimal(str(round(36000 * exp_scale, 2))),
                        entry_date=cur_date,
                        entry_timestamp=timezone.make_aware(datetime.combine(cur_date, time(11, 30))),
                        payment_method="BANK",
                        created_by=actor,
                    )
                if cur_date.day == 12:
                    FinancialEntry.objects.create(
                        business=business,
                        entry_type=FinancialEntry.TYPE_EXPENSE,
                        category="Utilities",
                        title="Electricity & Fiber Wi-Fi",
                        amount=Decimal(str(round(rng.uniform(4200, 5400) * exp_scale, 2))),
                        entry_date=cur_date,
                        entry_timestamp=timezone.make_aware(datetime.combine(cur_date, time(14, 20))),
                        payment_method="UPI",
                        created_by=actor,
                    )
                if d_offset % 4 == 0:
                    FinancialEntry.objects.create(
                        business=business,
                        entry_type=FinancialEntry.TYPE_EXPENSE,
                        category="Supplies",
                        title="Vendor Raw Stock & Packaging",
                        amount=Decimal(str(round(rng.uniform(2200, 3600) * exp_scale, 2))),
                        entry_date=cur_date,
                        entry_timestamp=timezone.make_aware(datetime.combine(cur_date, time(rng.randint(10, 17), 10))),
                        payment_method="UPI",
                        created_by=actor,
                    )
                if d_offset % 11 == 0:
                    FinancialEntry.objects.create(
                        business=business,
                        entry_type=FinancialEntry.TYPE_EXPENSE,
                        category="Marketing",
                        title="IG Reels & Local Creator Boost",
                        amount=Decimal(str(round(rng.uniform(1800, 2900) * exp_scale, 2))),
                        entry_date=cur_date,
                        entry_timestamp=timezone.make_aware(datetime.combine(cur_date, time(16, 45))),
                        payment_method="CARD",
                        created_by=actor,
                    )
                if d_offset % 18 == 0:
                    FinancialEntry.objects.create(
                        business=business,
                        entry_type=FinancialEntry.TYPE_INCOME,
                        category="Service Fee",
                        title="Pop-up Catering / Event Booth",
                        amount=Decimal(str(round(rng.uniform(5500, 9200) * exp_scale, 2))),
                        entry_date=cur_date,
                        entry_timestamp=timezone.make_aware(datetime.combine(cur_date, time(18, 0))),
                        payment_method="UPI",
                        created_by=actor,
                    )

            # Intentional realistic anomalies for AI Anomaly Detection demo
            anom_day_1 = today - timedelta(days=5)
            FinancialEntry.objects.create(
                business=business,
                entry_type=FinancialEntry.TYPE_EXPENSE,
                category="Supplies",
                title="Vendor Bulk Restock (Batch A)",
                amount=Decimal(str(round(14200 * exp_scale, 2))),
                entry_date=anom_day_1,
                entry_timestamp=timezone.make_aware(datetime.combine(anom_day_1, time(14, 10))),
                payment_method="UPI",
                reference_note="Check for duplicate entry",
                created_by=actor,
            )
            FinancialEntry.objects.create(
                business=business,
                entry_type=FinancialEntry.TYPE_EXPENSE,
                category="Supplies",
                title="Vendor Bulk Restock (Batch A - Re-entered)",
                amount=Decimal(str(round(14200 * exp_scale, 2))),
                entry_date=anom_day_1,
                entry_timestamp=timezone.make_aware(datetime.combine(anom_day_1, time(14, 12))),
                payment_method="UPI",
                reference_note="Potential duplicate billing",
                created_by=actor,
            )

            anom_day_2 = today - timedelta(days=3)
            FinancialEntry.objects.create(
                business=business,
                entry_type=FinancialEntry.TYPE_EXPENSE,
                category="Maintenance",
                title="Unscheduled Emergency Equipment Overhaul",
                amount=Decimal(str(round(46500 * exp_scale, 2))),
                entry_date=anom_day_2,
                entry_timestamp=timezone.make_aware(datetime.combine(anom_day_2, time(2, 35))),
                payment_method="BANK",
                reference_note="Logged after hours",
                created_by=actor,
            )

            anom_day_3 = today - timedelta(days=8)
            FinancialEntry.objects.create(
                business=business,
                entry_type=FinancialEntry.TYPE_EXPENSE,
                category="Marketing",
                title="Mega Creator Collab Payout (Typo Check?)",
                amount=Decimal(str(round(29800 * exp_scale, 2))),
                entry_date=anom_day_3,
                entry_timestamp=timezone.make_aware(datetime.combine(anom_day_3, time(19, 20))),
                payment_method="CARD",
                created_by=actor,
            )

        AuditLog.objects.create(
            business=business,
            actor=actor,
            actor_username=actor.username,
            action_type="DEMO_DATA_SEEDED",
            target_model="Business",
            target_id=business.id,
            summary=f"Seeded {days}-day operational dataset and calibrated ML pipelines.",
        )

    # Execute all 3 AI/ML pipelines
    run_forecast_pipeline(business, horizon_days=14)
    run_anomaly_detection(business)
    run_benchmark_pipeline(business)
