from decimal import Decimal
from django.core.management.base import BaseCommand

from core.models import Business, User
from core.seed_utils import populate_business_demo_data


class Command(BaseCommand):
    help = "Seed realistic multi-tenant demo businesses, RBAC users, 90-day datasets, and AI/ML snapshots."

    def handle(self, *args, **options):
        # Tenant 1: Drip & Brew Coffee Co. (Food & Beverage, INR)
        drip, _ = Business.objects.get_or_create(
            slug="drip-and-brew-co",
            defaults={
                "name": "Drip & Brew Coffee Co.",
                "sector": Business.SECTOR_FOOD,
                "currency_symbol": "₹",
                "default_tax_rate": Decimal("5.00"),
                "tax_id": "27AABCD1234E1Z5",
                "address": "Lane 7, Koregaon Park, Pune",
                "phone": "+91 98200 42069",
                "email": "hello@dripandbrew.in",
            },
        )

        owner_1, created = User.objects.get_or_create(
            username="ceo_aryan",
            defaults={
                "business": drip,
                "role": User.ROLE_OWNER,
                "display_name": "Aryan K. (Founder)",
                "email": "aryan@dripandbrew.in",
            },
        )
        if created:
            owner_1.set_password("demo1234")
            owner_1.save()

        mgr_1, created = User.objects.get_or_create(
            username="mgr_zara",
            defaults={
                "business": drip,
                "role": User.ROLE_MANAGER,
                "display_name": "Zara M. (Ops Lead)",
                "email": "zara@dripandbrew.in",
            },
        )
        if created:
            mgr_1.set_password("demo1234")
            mgr_1.save()

        staff_1, created = User.objects.get_or_create(
            username="pos_kabir",
            defaults={
                "business": drip,
                "role": User.ROLE_STAFF,
                "display_name": "Kabir R. (Barista POS)",
                "email": "kabir@dripandbrew.in",
            },
        )
        if created:
            staff_1.set_password("demo1234")
            staff_1.save()

        populate_business_demo_data(drip, owner_1, days=90)

        # Tenant 2: PixelCraft Merch Studio (Retail, USD) — proves multi-tenant isolation
        pixel, _ = Business.objects.get_or_create(
            slug="pixelcraft-merch",
            defaults={
                "name": "PixelCraft Merch Studio",
                "sector": Business.SECTOR_RETAIL,
                "currency_symbol": "$",
                "default_tax_rate": Decimal("8.25"),
                "tax_id": "US-EIN-94-33210",
                "address": "404 Crosby St, Austin, TX",
                "phone": "+1 512 555 0199",
                "email": "yo@pixelcraft.shop",
            },
        )
        owner_2, created = User.objects.get_or_create(
            username="pixel_owner",
            defaults={
                "business": pixel,
                "role": User.ROLE_OWNER,
                "display_name": "Maya Lin (Studio Owner)",
                "email": "maya@pixelcraft.shop",
            },
        )
        if created:
            owner_2.set_password("demo1234")
            owner_2.save()

        populate_business_demo_data(pixel, owner_2, days=45)

        self.stdout.write(
            self.style.SUCCESS(
                "Seeded Intellibiz workspaces: 'Drip & Brew Coffee Co.' (ceo_aryan/mgr_zara/pos_kabir) & 'PixelCraft Merch Studio' (pixel_owner). Password: demo1234"
            )
        )
