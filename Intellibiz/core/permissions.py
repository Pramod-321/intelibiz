from functools import wraps
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import HttpResponseForbidden
from django.shortcuts import redirect

from core.models import AuditLog, User


def get_client_ip(request):
    xff = request.META.get("HTTP_X_FORWARDED_FOR")
    if xff:
        return xff.split(",")[0].strip()
    return request.META.get("REMOTE_ADDR")


def log_audit(
    *,
    business,
    actor,
    action_type: str,
    target_model: str,
    target_id="",
    summary: str = "",
    metadata: dict | None = None,
    request=None,
):
    """Append an immutable AuditLog entry for sensitive state changes."""
    return AuditLog.objects.create(
        business=business,
        actor=actor if getattr(actor, "is_authenticated", False) else None,
        actor_username=getattr(actor, "username", "system"),
        action_type=action_type,
        target_model=target_model,
        target_id=str(target_id),
        summary=summary,
        metadata=metadata or {},
        ip_address=get_client_ip(request) if request else None,
    )


def role_required(*allowed_roles):
    """Enforce authentication, active tenant workspace, and least-privilege RBAC."""

    def decorator(view_func):
        @login_required
        @wraps(view_func)
        def _wrapped(request, *args, **kwargs):
            if not getattr(request, "business", None):
                messages.error(request, "No active business workspace found for this account.")
                return redirect("core:login")
            if request.user.role not in allowed_roles:
                if request.headers.get("X-Requested-With") == "XMLHttpRequest":
                    return HttpResponseForbidden("Access denied: insufficient role permissions.")
                messages.warning(
                    request,
                    f"Gatekept! Your role ({request.user.role_vibe}) doesn't have clearance for that move.",
                )
                return redirect("analytics:dashboard")
            return view_func(request, *args, **kwargs)

        return _wrapped

    return decorator


owner_required = role_required(User.ROLE_OWNER)
manager_or_owner_required = role_required(User.ROLE_OWNER, User.ROLE_MANAGER)
staff_or_above_required = role_required(User.ROLE_OWNER, User.ROLE_MANAGER, User.ROLE_STAFF)
