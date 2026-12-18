from decimal import Decimal
import json
from django.test import TestCase
from django.urls import reverse

from analytics.ml.anomaly import run_anomaly_detection
from analytics.ml.benchmarking import run_benchmark_pipeline
from analytics.ml.forecasting import run_forecast_pipeline
from analytics.models import AnomalyFlag
from core.models import AuditLog, Business, User
from core.seed_utils import populate_business_demo_data
from operations.models import FinancialEntry, Product, SaleInvoice, StockMovement
from operations.services import cancel_sale_invoice_atomic, create_sale_invoice_atomic, render_invoice_pdf


class IntellibizEndToEndTests(TestCase):
    def setUp(self):
        self.biz_a = Business.objects.create(
            name="Drip Test Cafe",
            sector=Business.SECTOR_FOOD,
            currency_symbol="₹",
            default_tax_rate=Decimal("5.00"),
        )
        self.owner_a = User.objects.create_user(
            username="owner_a", password="password123", business=self.biz_a, role=User.ROLE_OWNER
        )
        self.mgr_a = User.objects.create_user(
            username="mgr_a", password="password123", business=self.biz_a, role=User.ROLE_MANAGER
        )
        self.staff_a = User.objects.create_user(
            username="staff_a", password="password123", business=self.biz_a, role=User.ROLE_STAFF
        )

        self.biz_b = Business.objects.create(
            name="Pixel Test Studio",
            sector=Business.SECTOR_RETAIL,
            currency_symbol="$",
            default_tax_rate=Decimal("8.00"),
        )
        self.owner_b = User.objects.create_user(
            username="owner_b", password="password123", business=self.biz_b, role=User.ROLE_OWNER
        )

        self.sku_a = Product.objects.create(
            business=self.biz_a,
            sku="ESP-01",
            name="Espresso Shot",
            category="Coffee",
            unit="cup",
            purchase_cost=Decimal("40.00"),
            selling_price=Decimal("160.00"),
            stock_quantity=20,
            reorder_level=5,
        )
        self.sku_b = Product.objects.create(
            business=self.biz_b,
            sku="TEE-01",
            name="Pixel Tee",
            category="Apparel",
            unit="pcs",
            purchase_cost=Decimal("10.00"),
            selling_price=Decimal("30.00"),
            stock_quantity=15,
            reorder_level=3,
        )

    def test_atomic_invoice_creation_and_insufficient_stock_rollback(self):
        # Insufficient stock must fail atomically and not create an invoice or alter stock
        with self.assertRaises(ValueError):
            create_sale_invoice_atomic(
                business=self.biz_a,
                actor=self.staff_a,
                customer_name="Test Buyer",
                customer_phone="",
                items_payload=[{"product_id": self.sku_a.id, "quantity": 999}],
            )
        self.sku_a.refresh_from_db()
        self.assertEqual(self.sku_a.stock_quantity, 20)
        self.assertEqual(SaleInvoice.objects.filter(business=self.biz_a).count(), 0)

        # Valid sale deducts stock, logs StockMovement, and triggers low-stock alert when <= reorder_level
        invoice, low_alerts = create_sale_invoice_atomic(
            business=self.biz_a,
            actor=self.staff_a,
            customer_name="Aarav",
            customer_phone="9999999999",
            items_payload=[{"product_id": self.sku_a.id, "quantity": 16}],
            discount_percent=Decimal("10.00"),
            tax_percent=Decimal("5.00"),
        )
        self.sku_a.refresh_from_db()
        self.assertEqual(self.sku_a.stock_quantity, 4)
        self.assertEqual(len(low_alerts), 1)
        self.assertEqual(StockMovement.objects.filter(product=self.sku_a, movement_type=StockMovement.TYPE_SALE).count(), 1)
        # 16 * 160 = 2560; -10% = 2304; +5% tax = 2419.20
        self.assertEqual(invoice.grand_total, Decimal("2419.20"))

        # PDF export renders valid PDF bytes
        pdf_bytes = render_invoice_pdf(invoice)
        self.assertTrue(pdf_bytes.startswith(b"%PDF-"))

        # Cancelling invoice restores stock and logs AuditLog
        cancel_sale_invoice_atomic(invoice=invoice, actor=self.mgr_a, reason="Customer changed mind")
        self.sku_a.refresh_from_db()
        self.assertEqual(self.sku_a.stock_quantity, 20)
        self.assertTrue(AuditLog.objects.filter(business=self.biz_a, action_type="INVOICE_CANCELLED").exists())

    def test_multi_tenant_isolation_prevents_idor(self):
        inv_a, _ = create_sale_invoice_atomic(
            business=self.biz_a,
            actor=self.owner_a,
            customer_name="Tenant A Customer",
            customer_phone="",
            items_payload=[{"product_id": self.sku_a.id, "quantity": 2}],
        )
        self.client.force_login(self.owner_b)

        # Tenant B cannot view Tenant A's invoice or download its PDF
        resp = self.client.get(reverse("operations:invoice_detail", args=[inv_a.pk]))
        self.assertEqual(resp.status_code, 404)
        resp_pdf = self.client.get(reverse("operations:invoice_pdf", args=[inv_a.pk]))
        self.assertEqual(resp_pdf.status_code, 404)

        # Tenant B cannot adjust Tenant A's product stock
        resp_adj = self.client.post(
            reverse("operations:stock_adjust", args=[self.sku_a.id]),
            {"mode": "restock", "quantity": 10},
        )
        self.assertEqual(resp_adj.status_code, 404)

    def test_rbac_least_privilege_enforcement(self):
        self.client.force_login(self.staff_a)
        # Staff can access dashboard, POS, inventory
        self.assertEqual(self.client.get(reverse("analytics:dashboard")).status_code, 200)
        self.assertEqual(self.client.get(reverse("operations:pos_create")).status_code, 200)
        self.assertEqual(self.client.get(reverse("operations:inventory_list")).status_code, 200)

        # Staff is redirected (blocked) from manager/owner routes
        self.assertEqual(self.client.get(reverse("operations:ledger_list")).status_code, 302)
        self.assertEqual(self.client.get(reverse("analytics:ml_hub")).status_code, 302)
        self.assertEqual(self.client.get(reverse("core:staff_list")).status_code, 302)

        # Manager can access ML Hub & Ledger, but not Owner-only staff/settings
        self.client.force_login(self.mgr_a)
        self.assertEqual(self.client.get(reverse("operations:ledger_list")).status_code, 200)
        self.assertEqual(self.client.get(reverse("analytics:ml_hub")).status_code, 200)
        self.assertEqual(self.client.get(reverse("core:staff_list")).status_code, 302)
        self.assertEqual(self.client.get(reverse("core:settings")).status_code, 302)

        # Owner can access staff & settings
        self.client.force_login(self.owner_a)
        self.assertEqual(self.client.get(reverse("core:staff_list")).status_code, 200)
        self.assertEqual(self.client.get(reverse("core:settings")).status_code, 200)

    def test_ml_cold_start_and_full_pipelines(self):
        # Cold-start baseline (< 21 days)
        fc_cold = run_forecast_pipeline(self.biz_a, horizon_days=7)
        self.assertIn("Cold-Start", fc_cold.model_used)
        self.assertEqual(len(fc_cold.series["forecast_revenue"]), 7)

        # Populate 60 days & verify full Scikit-learn Ridge + IsolationForest + Cosine Benchmarking
        populate_business_demo_data(self.biz_a, self.owner_a, days=60)
        fc_full = run_forecast_pipeline(self.biz_a, horizon_days=14)
        self.assertIn("Ridge", fc_full.model_used)
        self.assertEqual(len(fc_full.series["forecast_revenue"]), 14)

        flags = run_anomaly_detection(self.biz_a)
        self.assertGreater(len(flags), 0)

        bench = run_benchmark_pipeline(self.biz_a)
        self.assertGreaterEqual(bench.similarity_score, 0.0)
        self.assertLessEqual(bench.similarity_score, 100.0)

        # Manager async anomaly review workflow
        self.client.force_login(self.mgr_a)
        flag = flags[0]
        res = self.client.post(
            reverse("analytics:anomaly_review", args=[flag.id]),
            {"status": AnomalyFlag.STATUS_VERIFIED},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(res.status_code, 200)
        self.assertTrue(json.loads(res.content)["ok"])
        flag.refresh_from_db()
        self.assertEqual(flag.status, AnomalyFlag.STATUS_VERIFIED)

    def test_all_primary_views_render_cleanly(self):
        populate_business_demo_data(self.biz_a, self.owner_a, days=35)
        self.client.force_login(self.owner_a)

        routes = [
            reverse("analytics:dashboard"),
            reverse("analytics:ml_hub"),
            reverse("operations:inventory_list"),
            reverse("operations:stock_movements"),
            reverse("operations:invoice_list"),
            reverse("operations:pos_create"),
            reverse("operations:ledger_list"),
            reverse("core:staff_list"),
            reverse("core:settings"),
            reverse("core:audit_log"),
        ]
        for url in routes:
            resp = self.client.get(url)
            self.assertEqual(resp.status_code, 200, f"Failed rendering {url}")

        inv = SaleInvoice.objects.filter(business=self.biz_a).first()
        self.assertIsNotNone(inv)
        self.assertEqual(self.client.get(reverse("operations:invoice_detail", args=[inv.pk])).status_code, 200)
        pdf_resp = self.client.get(reverse("operations:invoice_pdf", args=[inv.pk]))
        self.assertEqual(pdf_resp.status_code, 200)
        self.assertTrue(pdf_resp.content.startswith(b"%PDF-"))
