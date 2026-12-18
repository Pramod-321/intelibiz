from decimal import Decimal
from django.contrib.auth.models import AbstractUser
from django.db import models
from django.utils.text import slugify


class Business(models.Model):
    """Isolated multi-tenant workspace representing an MSME or small enterprise."""

    SECTOR_RETAIL = "RETAIL"
    SECTOR_FOOD = "FOOD_BEVERAGE"
    SECTOR_SERVICES = "SERVICES"
    SECTOR_CHOICES = [
        (SECTOR_RETAIL, "Retail & Merch"),
        (SECTOR_FOOD, "Food & Beverage"),
        (SECTOR_SERVICES, "Services & Agency"),
    ]

    CURRENCY_CHOICES = [
        ("₹", "INR (₹)"),
        ("$", "USD ($)"),
        ("€", "EUR (€)"),
        ("£", "GBP (£)"),
    ]

    name = models.CharField(max_length=160)
    slug = models.SlugField(max_length=180, unique=True, blank=True)
    sector = models.CharField(max_length=24, choices=SECTOR_CHOICES, default=SECTOR_RETAIL)
    currency_symbol = models.CharField(max_length=8, choices=CURRENCY_CHOICES, default="₹")
    default_tax_rate = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal("18.00"))
    tax_id = models.CharField(max_length=64, blank=True, help_text="GSTIN / Tax ID (optional)")
    address = models.TextField(blank=True)
    phone = models.CharField(max_length=32, blank=True)
    email = models.EmailField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name_plural = "Businesses"
        ordering = ["name"]

    def save(self, *args, **kwargs):
        if not self.slug:
            base = slugify(self.name) or "workspace"
            candidate = base
            idx = 1
            while Business.objects.filter(slug=candidate).exclude(pk=self.pk).exists():
                idx += 1
                candidate = f"{base}-{idx}"
            self.slug = candidate
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.name} ({self.get_sector_display()})"


class User(AbstractUser):
    """Custom user scoped to a Business workspace with RBAC role."""

    ROLE_OWNER = "OWNER"
    ROLE_MANAGER = "MANAGER"
    ROLE_STAFF = "STAFF"
    ROLE_CHOICES = [
        (ROLE_OWNER, "Owner (CEO Mode)"),
        (ROLE_MANAGER, "Manager (Ops Lead)"),
        (ROLE_STAFF, "Staff (Frontline POS)"),
    ]

    business = models.ForeignKey(
        Business,
        on_delete=models.CASCADE,
        related_name="members",
        null=True,
        blank=True,
    )
    role = models.CharField(max_length=16, choices=ROLE_CHOICES, default=ROLE_OWNER)
    display_name = models.CharField(max_length=120, blank=True)
    phone = models.CharField(max_length=32, blank=True)

    @property
    def is_owner(self) -> bool:
        return self.role == self.ROLE_OWNER

    @property
    def is_manager(self) -> bool:
        return self.role == self.ROLE_MANAGER

    @property
    def is_staff_role(self) -> bool:
        return self.role == self.ROLE_STAFF

    @property
    def is_manager_or_owner(self) -> bool:
        return self.role in (self.ROLE_OWNER, self.ROLE_MANAGER)

    @property
    def friendly_name(self) -> str:
        return self.display_name or self.get_full_name() or self.username

    @property
    def role_vibe(self) -> str:
        mapping = {
            self.ROLE_OWNER: "CEO / Owner",
            self.ROLE_MANAGER: "Ops Manager",
            self.ROLE_STAFF: "POS Crew",
        }
        return mapping.get(self.role, self.role)

    def __str__(self):
        biz = self.business.name if self.business else "Platform"
        return f"{self.username} [{self.role}] @ {biz}"


class AuditLog(models.Model):
    """Immutable audit trail for sensitive business state mutations."""

    business = models.ForeignKey(Business, on_delete=models.CASCADE, related_name="audit_logs")
    actor = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="audit_actions")
    actor_username = models.CharField(max_length=150)
    action_type = models.CharField(max_length=64, db_index=True)
    target_model = models.CharField(max_length=64)
    target_id = models.CharField(max_length=64, blank=True)
    summary = models.TextField()
    metadata = models.JSONField(default=dict, blank=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"[{self.created_at:%Y-%m-%d %H:%M}] {self.actor_username}: {self.action_type}"
