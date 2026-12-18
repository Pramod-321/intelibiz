from operations.models import Product
from analytics.models import AnomalyFlag


def tenant_context(request):
    """Inject workspace badge counts and tenant metadata into all templates."""
    biz = getattr(request, "business", None)
    if not biz or not request.user.is_authenticated:
        return {
            "active_business": None,
            "nav_low_stock_count": 0,
            "nav_pending_anomalies": 0,
        }

    from django.db.models import F

    low_stock_count = Product.objects.filter(
        business=biz, is_active=True, stock_quantity__lte=F("reorder_level")
    ).count()
    pending_anomalies = AnomalyFlag.objects.filter(
        business=biz, status=AnomalyFlag.STATUS_PENDING
    ).count()

    return {
        "active_business": biz,
        "nav_low_stock_count": low_stock_count,
        "nav_pending_anomalies": pending_anomalies,
    }
