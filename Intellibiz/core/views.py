from decimal import Decimal
from django.contrib import messages
from django.contrib.auth import authenticate, login, logout
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from core.models import AuditLog, Business, User
from core.permissions import log_audit, manager_or_owner_required, owner_required
from core.seed_utils import populate_business_demo_data

DEMO_USERNAMES = {"ceo_aryan", "mgr_zara", "pos_kabir", "pixel_owner"}


def login_view(request):
    if request.user.is_authenticated and getattr(request, "business", None):
        return redirect("analytics:dashboard")

    if request.method == "POST":
        username = request.POST.get("username", "").strip()
        password = request.POST.get("password", "")
        user = authenticate(request, username=username, password=password)
        if user is not None and user.is_active:
            if user.business is None and not user.is_superuser:
                messages.error(request, "No business workspace linked to this account.")
            else:
                login(request, user)
                messages.success(request, f"Welcome back, {user.friendly_name}! Vibes are locked in.")
                return redirect("analytics:dashboard")
        else:
            messages.error(request, "Invalid username or password — double-check the credentials.")

    demo_accounts = User.objects.filter(username__in=DEMO_USERNAMES).select_related("business")
    return render(request, "core/login.html", {"demo_accounts": demo_accounts})


@require_POST
def demo_login_view(request):
    username = request.POST.get("username", "").strip()
    if username not in DEMO_USERNAMES:
        messages.error(request, "Demo account not recognized.")
        return redirect("core:login")
    user = User.objects.filter(username=username, is_active=True).select_related("business").first()
    if not user:
        messages.error(request, "Demo data not seeded yet. Run `python manage.py seed_demo`.")
        return redirect("core:login")
    login(request, user)
    messages.success(
        request,
        f"Logged in as {user.friendly_name} ({user.role_vibe}) @ {user.business.name}.",
    )
    return redirect("analytics:dashboard")


def register_workspace_view(request):
    if request.user.is_authenticated and getattr(request, "business", None):
        return redirect("analytics:dashboard")

    if request.method == "POST":
        biz_name = request.POST.get("business_name", "").strip()
        sector = request.POST.get("sector", Business.SECTOR_RETAIL)
        currency = request.POST.get("currency_symbol", "₹")
        tax_rate_raw = request.POST.get("default_tax_rate", "18.00")
        display_name = request.POST.get("display_name", "").strip()
        username = request.POST.get("username", "").strip()
        email = request.POST.get("email", "").strip()
        password = request.POST.get("password", "")
        seed_demo = request.POST.get("seed_demo") == "on"

        if not biz_name or not username or len(password) < 6:
            messages.error(request, "Business name, username, and a 6+ char password are required.")
        elif User.objects.filter(username=username).exists():
            messages.error(request, f"Username '{username}' is already taken — pick another main-character handle.")
        else:
            try:
                tax_rate = Decimal(tax_rate_raw or "18.00")
            except Exception:
                tax_rate = Decimal("18.00")

            with transaction.atomic():
                biz = Business.objects.create(
                    name=biz_name,
                    sector=sector,
                    currency_symbol=currency,
                    default_tax_rate=tax_rate,
                    email=email,
                )
                owner = User.objects.create_user(
                    username=username,
                    email=email,
                    password=password,
                    business=biz,
                    role=User.ROLE_OWNER,
                    display_name=display_name or username,
                )
                log_audit(
                    business=biz,
                    actor=owner,
                    action_type="WORKSPACE_CREATED",
                    target_model="Business",
                    target_id=biz.id,
                    summary=f"Created workspace '{biz.name}' ({biz.get_sector_display()})",
                    request=request,
                )

            if seed_demo:
                populate_business_demo_data(biz, owner, days=60)

            login(request, owner)
            messages.success(request, f"Workspace '{biz.name}' is live! Let's cook.")
            return redirect("analytics:dashboard")

    return render(
        request,
        "core/register.html",
        {
            "sector_choices": Business.SECTOR_CHOICES,
            "currency_choices": Business.CURRENCY_CHOICES,
        },
    )


@require_POST
def logout_view(request):
    logout(request)
    messages.info(request, "Signed out cleanly. Catch you on the next grind.")
    return redirect("core:login")


@owner_required
def staff_list_view(request):
    biz = request.business
    if request.method == "POST":
        action = request.POST.get("action")
        if action == "create":
            username = request.POST.get("username", "").strip()
            display_name = request.POST.get("display_name", "").strip()
            email = request.POST.get("email", "").strip()
            role = request.POST.get("role", User.ROLE_STAFF)
            password = request.POST.get("password", "")

            if not username or len(password) < 6:
                messages.error(request, "Username and 6+ char password required.")
            elif User.objects.filter(username=username).exists():
                messages.error(request, f"Handle '{username}' already exists.")
            elif role not in dict(User.ROLE_CHOICES):
                messages.error(request, "Invalid role.")
            else:
                member = User.objects.create_user(
                    username=username,
                    email=email,
                    password=password,
                    business=biz,
                    role=role,
                    display_name=display_name or username,
                )
                log_audit(
                    business=biz,
                    actor=request.user,
                    action_type="STAFF_CREATED",
                    target_model="User",
                    target_id=member.id,
                    summary=f"Added {member.username} as {member.get_role_display()}",
                    request=request,
                )
                messages.success(request, f"Added {member.friendly_name} to the squad ({member.role_vibe}).")
                return redirect("core:staff_list")

        elif action == "update_role":
            member_id = request.POST.get("member_id")
            new_role = request.POST.get("role")
            member = get_object_or_404(User, pk=member_id, business=biz)
            if member == request.user and new_role != User.ROLE_OWNER:
                messages.error(request, "You can't demote yourself from Owner while logged in.")
            elif new_role in dict(User.ROLE_CHOICES):
                old_role = member.role
                member.role = new_role
                member.save(update_fields=["role"])
                log_audit(
                    business=biz,
                    actor=request.user,
                    action_type="STAFF_ROLE_UPDATED",
                    target_model="User",
                    target_id=member.id,
                    summary=f"Changed {member.username} role from {old_role} -> {new_role}",
                    request=request,
                )
                messages.success(request, f"Updated {member.friendly_name}'s role to {member.role_vibe}.")
            return redirect("core:staff_list")

        elif action == "toggle_active":
            member_id = request.POST.get("member_id")
            member = get_object_or_404(User, pk=member_id, business=biz)
            if member == request.user:
                messages.error(request, "Cannot deactivate your own active session.")
            else:
                member.is_active = not member.is_active
                member.save(update_fields=["is_active"])
                log_audit(
                    business=biz,
                    actor=request.user,
                    action_type="STAFF_STATUS_TOGGLED",
                    target_model="User",
                    target_id=member.id,
                    summary=f"{'Activated' if member.is_active else 'Deactivated'} user {member.username}",
                    request=request,
                )
                messages.success(
                    request,
                    f"{member.friendly_name} is now {'active' if member.is_active else 'paused'}.",
                )
            return redirect("core:staff_list")

    members = User.objects.filter(business=biz).order_by("role", "username")
    return render(
        request,
        "core/staff_list.html",
        {"members": members, "role_choices": User.ROLE_CHOICES},
    )


@owner_required
def business_settings_view(request):
    biz = request.business
    if request.method == "POST":
        action = request.POST.get("action", "save_settings")
        if action == "seed_demo_data":
            populate_business_demo_data(biz, request.user, days=90)
            messages.success(
                request,
                "90-day realistic dataset dropped & all 3 ML engines calibrated! Check the dashboard.",
            )
            return redirect("analytics:dashboard")

        biz.name = request.POST.get("name", biz.name).strip() or biz.name
        biz.sector = request.POST.get("sector", biz.sector)
        biz.currency_symbol = request.POST.get("currency_symbol", biz.currency_symbol)
        try:
            biz.default_tax_rate = Decimal(request.POST.get("default_tax_rate", str(biz.default_tax_rate)))
        except Exception:
            pass
        biz.tax_id = request.POST.get("tax_id", "").strip()
        biz.address = request.POST.get("address", "").strip()
        biz.phone = request.POST.get("phone", "").strip()
        biz.email = request.POST.get("email", "").strip()
        biz.save()

        log_audit(
            business=biz,
            actor=request.user,
            action_type="BUSINESS_SETTINGS_UPDATED",
            target_model="Business",
            target_id=biz.id,
            summary=f"Updated workspace settings for '{biz.name}' ({biz.get_sector_display()}, {biz.currency_symbol})",
            request=request,
        )
        messages.success(request, "Workspace settings saved cleanly.")
        return redirect("core:settings")

    return render(
        request,
        "core/settings.html",
        {
            "sector_choices": Business.SECTOR_CHOICES,
            "currency_choices": Business.CURRENCY_CHOICES,
        },
    )


@manager_or_owner_required
def audit_log_view(request):
    biz = request.business
    action_filter = request.GET.get("action", "").strip()
    qs = AuditLog.objects.filter(business=biz)
    if action_filter:
        qs = qs.filter(action_type=action_filter)
    action_types = (
        AuditLog.objects.filter(business=biz)
        .values_list("action_type", flat=True)
        .distinct()
        .order_by("action_type")
    )
    return render(
        request,
        "core/audit_log.html",
        {
            "logs": qs[:200],
            "action_types": action_types,
            "action_filter": action_filter,
        },
    )
