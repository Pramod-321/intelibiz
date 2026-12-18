from decimal import Decimal
from django.conf import settings
from django.db import models
from django.utils import timezone

from core.models import Business


class Product(models.Model):
    """Inventory SKU item scoped strictly to a Business tenant."""

    UNIT_CHOICES = [
        ("pcs", "Pieces (pcs)"),
        ("kg", "Kilograms (kg)"),
        ("L", "Liters (L)"),
        ("box", "Boxes"),
        ("pack", "Packs"),
        ("cup", "Cups / Servings"),
    ]

    business = models.ForeignKey(Business, on_delete=models.CASCADE, related_name="products")
    sku = models.CharField(max_length=64)
    name = models.CharField(max_length=160)
    category = models.CharField(max_length=80, default="General")
    unit = models.CharField(max_length=16, choices=UNIT_CHOICES, default="pcs")
    purchase_cost = models.DecimalField(max_digits=12, decimal_places=2)
    selling_price = models.DecimalField(max_digits=12, decimal_places=2)
    stock_quantity = models.IntegerField(default=0)
    reorder_level = models.IntegerField(default=10)
    tax_slab_percent = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal("18.00"))
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name"]
        constraints = [
            models.UniqueConstraint(fields=["business", "sku"], name="uniq_business_sku"),
        ]

    @property
    def is_low_stock(self) -> bool:
        return self.stock_quantity <= self.reorder_level

    @property
    def stock_value(self) -> Decimal:
        return Decimal(self.stock_quantity) * self.purchase_cost

    @property
    def margin_percent(self) -> float:
        if self.selling_price <= 0:
            return 0.0
        return float(((self.selling_price - self.purchase_cost) / self.selling_price) * Decimal("100"))

    def __str__(self):
        return f"{self.sku} — {self.name} ({self.stock_quantity} {self.unit})"


class StockMovement(models.Model):
    """Immutable inventory ledger tracking every stock mutation."""

    TYPE_RESTOCK = "RESTOCK"
    TYPE_SALE = "SALE_DEDUCTION"
    TYPE_ADJUSTMENT = "MANUAL_ADJUSTMENT"
    TYPE_CANCEL_RETURN = "INVOICE_CANCEL_RETURN"

    MOVEMENT_CHOICES = [
        (TYPE_RESTOCK, "Restock"),
        (TYPE_SALE, "Sale Deduction"),
        (TYPE_ADJUSTMENT, "Manual Adjustment"),
        (TYPE_CANCEL_RETURN, "Invoice Cancel Return"),
    ]

    business = models.ForeignKey(Business, on_delete=models.CASCADE, related_name="stock_movements")
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name="movements")
    movement_type = models.CharField(max_length=32, choices=MOVEMENT_CHOICES)
    quantity_delta = models.IntegerField()
    stock_after = models.IntegerField()
    reference = models.CharField(max_length=120, blank=True)
    note = models.CharField(max_length=255, blank=True)
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True
    )
    created_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        sign = "+" if self.quantity_delta >= 0 else ""
        return f"{self.product.sku}: {sign}{self.quantity_delta} ({self.movement_type})"


class SaleInvoice(models.Model):
    """Multi-item sales invoice committed atomically with inventory deduction."""

    STATUS_COMPLETED = "COMPLETED"
    STATUS_CANCELLED = "CANCELLED"
    STATUS_CHOICES = [
        (STATUS_COMPLETED, "Completed"),
        (STATUS_CANCELLED, "Cancelled"),
    ]

    PAYMENT_CHOICES = [
        ("UPI", "UPI / QR"),
        ("CARD", "Card"),
        ("CASH", "Cash"),
        ("BANK", "Bank Transfer"),
    ]

    business = models.ForeignKey(Business, on_delete=models.CASCADE, related_name="invoices")
    invoice_number = models.CharField(max_length=40)
    customer_name = models.CharField(max_length=160, default="Walk-in Customer")
    customer_phone = models.CharField(max_length=32, blank=True)
    subtotal = models.DecimalField(max_digits=14, decimal_places=2)
    discount_percent = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal("0.00"))
    discount_amount = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0.00"))
    tax_percent = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal("0.00"))
    tax_amount = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0.00"))
    grand_total = models.DecimalField(max_digits=14, decimal_places=2)
    payment_method = models.CharField(max_length=16, choices=PAYMENT_CHOICES, default="UPI")
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default=STATUS_COMPLETED, db_index=True)
    notes = models.TextField(blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_invoices",
    )
    cancelled_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="cancelled_invoices",
    )
    cancel_reason = models.CharField(max_length=255, blank=True)
    invoice_date = models.DateTimeField(default=timezone.now, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-invoice_date", "-id"]
        constraints = [
            models.UniqueConstraint(fields=["business", "invoice_number"], name="uniq_business_invoice_no"),
        ]

    def __str__(self):
        return f"{self.invoice_number} — {self.grand_total}"


class SaleItem(models.Model):
    """Line item belonging to a SaleInvoice."""

    invoice = models.ForeignKey(SaleInvoice, on_delete=models.CASCADE, related_name="items")
    product = models.ForeignKey(Product, on_delete=models.SET_NULL, null=True, related_name="sale_items")
    product_name_snapshot = models.CharField(max_length=160)
    sku_snapshot = models.CharField(max_length=64)
    quantity = models.PositiveIntegerField()
    unit_price = models.DecimalField(max_digits=12, decimal_places=2)
    purchase_cost_snapshot = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    line_total = models.DecimalField(max_digits=14, decimal_places=2)

    def __str__(self):
        return f"{self.product_name_snapshot} x {self.quantity}"


class FinancialEntry(models.Model):
    """Categorized operational expense or non-invoice miscellaneous income."""

    TYPE_EXPENSE = "EXPENSE"
    TYPE_INCOME = "INCOME"
    TYPE_CHOICES = [
        (TYPE_EXPENSE, "Expense"),
        (TYPE_INCOME, "Misc Income"),
    ]

    EXPENSE_CATEGORIES = [
        "Rent",
        "Utilities",
        "Payroll",
        "Supplies",
        "Marketing",
        "Logistics",
        "Maintenance",
        "Equipment",
        "Other",
    ]
    INCOME_CATEGORIES = [
        "Service Fee",
        "Consulting",
        "Refund / Rebate",
        "Sponsorship",
        "Other",
    ]

    business = models.ForeignKey(Business, on_delete=models.CASCADE, related_name="financial_entries")
    entry_type = models.CharField(max_length=16, choices=TYPE_CHOICES, db_index=True)
    category = models.CharField(max_length=64, db_index=True)
    title = models.CharField(max_length=180)
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    entry_date = models.DateField(default=timezone.localdate, db_index=True)
    entry_timestamp = models.DateTimeField(default=timezone.now)
    payment_method = models.CharField(max_length=24, default="UPI")
    reference_note = models.TextField(blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-entry_date", "-id"]

    def __str__(self):
        return f"[{self.entry_type}] {self.category}: {self.title} ({self.amount})"
