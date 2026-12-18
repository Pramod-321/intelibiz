from django.contrib import messages
from django.contrib.auth import logout
from django.shortcuts import redirect


class TenantScopingMiddleware:
    """Attaches request.business cleanly and guards authenticated sessions without a workspace."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        request.business = None
        if request.user.is_authenticated:
            biz = getattr(request.user, "business", None)
            if biz is None and not request.user.is_superuser:
                # Prevent orphaned non-superuser sessions from accessing tenant routes
                if not request.path.startswith("/auth/") and not request.path.startswith("/admin/"):
                    logout(request)
                    messages.error(request, "Workspace session missing — log back in to lock in your tenant.")
                    return redirect("core:login")
            request.business = biz
        return self.get_response(request)
