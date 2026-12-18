from collections import defaultdict
from datetime import timedelta
from decimal import Decimal
import json

from django.contrib import messages
from django.db.models import F, Sum
from django.db.models.functions import TruncMonth
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from analytics.ml.anomaly import run_anomaly_detection
from analytics.ml.benchmarking import run_benchmark_pipeline
from analytics.ml.forecasting import run_forecast_pipeline
from analytics.models import AnomalyFlag, BenchmarkSnapshot, ForecastSnapshot
from core.permissions import log_audit, manager_or_owner_required, staff_or_above_required
from operations.models import FinancialEntry, Product, SaleInvoice


@staff_or_above_required
def dashboard_view(request):
    biz = request.business
    today = timezone.localdate()

    # Core KPIs
    completed_invoices = SaleInvoice.objects.filter(business=biz, status=SaleInvoice.STATUS_COMPLETED)
    sales_total = completed_invoices.aggregate(s=Sum("grand_total"))["s"] or Decimal("0.00")
    misc_income_total = (
        FinancialEntry.objects.filter(business=biz, entry_type=FinancialEntry.TYPE_INCOME).aggregate(s=Sum("amount"))["s"]
        or Decimal("0.00")
    )
    total_revenue = sales_total + misc_income_total
    total_expenses = (
        FinancialEntry.objects.filter(business=biz, entry_type=FinancialEntry.TYPE_EXPENSE).aggregate(s=Sum("amount"))["s"]
        or Decimal("0.00")
    )
    net_profit = total_revenue - total_expenses

    active_products = Product.objects.filter(business=biz, is_active=True)
    stock_valuation = sum(p.stock_value for p in active_products)
    low_stock_products = list(active_products.filter(stock_quantity__lte=F("reorder_level"))[:6])
    low_stock_count = active_products.filter(stock_quantity__lte=F("reorder_level")).count()

    # Monthly Cash Flow (Grouped Bar Chart)
    monthly_rev = defaultdict(float)
    monthly_exp = defaultdict(float)

    for row in (
        completed_invoices.annotate(m=TruncMonth("invoice_date"))
        .values("m")
        .annotate(total=Sum("grand_total"))
    ):
        if row["m"]:
            monthly_rev[row["m"].strftime("%b %Y")] += float(row["total"] or 0)

    for row in (
        FinancialEntry.objects.filter(business=biz, entry_type=FinancialEntry.TYPE_INCOME)
        .annotate(m=TruncMonth("entry_date"))
        .values("m")
        .annotate(total=Sum("amount"))
    ):
        if row["m"]:
            monthly_rev[row["m"].strftime("%b %Y")] += float(row["total"] or 0)

    for row in (
        FinancialEntry.objects.filter(business=biz, entry_type=FinancialEntry.TYPE_EXPENSE)
        .annotate(m=TruncMonth("entry_date"))
        .values("m")
        .annotate(total=Sum("amount"))
    ):
        if row["m"]:
            monthly_exp[row["m"].strftime("%b %Y")] += float(row["total"] or 0)

    # Sort chronological months up to last 6
    month_keys = []
    for i in range(5, -1, -1):
        d = (today.replace(day=1) - timedelta(days=i * 28)).replace(day=1)
        lbl = d.strftime("%b %Y")
        if lbl not in month_keys:
            month_keys.append(lbl)
    cashflow_chart = {
        "labels": month_keys,
        "revenue": [round(monthly_rev.get(k, 0.0), 2) for k in month_keys],
        "expense": [round(monthly_exp.get(k, 0.0), 2) for k in month_keys],
    }

    # Expense Categories (Doughnut Chart)
    exp_cats = list(
        FinancialEntry.objects.filter(business=biz, entry_type=FinancialEntry.TYPE_EXPENSE)
        .values("category")
        .annotate(total=Sum("amount"))
        .order_by("-total")[:7]
    )
    expense_chart = {
        "labels": [r["category"] for r in exp_cats] or ["No Expenses"],
        "values": [round(float(r["total"]), 2) for r in exp_cats] or [0],
    }

    # Latest ML Snapshots (auto-generate lightweight baseline if absent and data exists)
    forecast = ForecastSnapshot.objects.filter(business=biz).first()
    if not forecast:
        forecast = run_forecast_pipeline(biz, horizon_days=14)

    benchmark = BenchmarkSnapshot.objects.filter(business=biz).first()
    if not benchmark and completed_invoices.exists():
        benchmark = run_benchmark_pipeline(biz)

    pending_anomalies = list(
        AnomalyFlag.objects.filter(business=biz, status=AnomalyFlag.STATUS_PENDING)[:5]
    )
    recent_invoices = list(completed_invoices.select_related("created_by")[:6])
    is_cold_workspace = (not active_products.exists()) and (not completed_invoices.exists())

    return render(
        request,
        "analytics/dashboard.html",
        {
            "total_revenue": total_revenue,
            "total_expenses": total_expenses,
            "net_profit": net_profit,
            "stock_valuation": stock_valuation,
            "low_stock_count": low_stock_count,
            "low_stock_products": low_stock_products,
            "pending_anomalies": pending_anomalies,
            "recent_invoices": recent_invoices,
            "forecast": forecast,
            "benchmark": benchmark,
            "cashflow_chart_json": json.dumps(cashflow_chart),
            "expense_chart_json": json.dumps(expense_chart),
            "forecast_series_json": json.dumps(forecast.series if forecast else {}),
            "is_cold_workspace": is_cold_workspace,
        },
    )


@manager_or_owner_required
def ml_hub_view(request):
    biz = request.business
    horizon = int(request.GET.get("horizon", 14)) if str(request.GET.get("horizon", "14")).isdigit() else 14
    if horizon not in (7, 14, 30):
        horizon = 14

    if request.method == "POST":
        action = request.POST.get("action")
        if action == "run_forecast":
            horizon = int(request.POST.get("horizon", 14))
            snap = run_forecast_pipeline(biz, horizon_days=horizon)
            messages.success(
                request,
                f"Crystal Ball refreshed ({snap.horizon_days}d horizon via {snap.model_used}).",
            )
            return redirect(f"{request.path}?horizon={snap.horizon_days}#forecast")

        elif action == "run_anomaly":
            flags = run_anomaly_detection(biz)
            pending_cnt = sum(1 for f in flags if f.status == AnomalyFlag.STATUS_PENDING)
            messages.success(
                request,
                f"Sus Radar scan done — {len(flags)} total anomalies tracked ({pending_cnt} need a vibe check).",
            )
            return redirect(f"{request.path}#anomalies")

        elif action == "run_benchmark":
            snap = run_benchmark_pipeline(biz)
            messages.success(
                request,
                f"Benchmarking updated: {snap.overall_percentile:.0f}th percentile in {snap.sector} (Cosine match {snap.similarity_score:.1f}%).",
            )
            return redirect(f"{request.path}#benchmark")

    forecast = ForecastSnapshot.objects.filter(business=biz, horizon_days=horizon).first()
    if not forecast:
        forecast = run_forecast_pipeline(biz, horizon_days=horizon)

    anomalies = list(AnomalyFlag.objects.filter(business=biz).order_by("status", "-anomaly_score"))
    if not anomalies:
        anomalies = run_anomaly_detection(biz)

    benchmark = BenchmarkSnapshot.objects.filter(business=biz).first()
    if not benchmark:
        benchmark = run_benchmark_pipeline(biz)

    # Prepare Benchmark Bar Comparison JSON for Chart.js
    bench_chart = {"labels": [], "yours": [], "median": [], "top": []}
    if benchmark and benchmark.metrics:
        for key in ("gross_margin_pct", "expense_to_rev_pct", "inventory_turnover"):
            m = benchmark.metrics.get(key)
            if m:
                bench_chart["labels"].append(m["label"])
                bench_chart["yours"].append(m["value"])
                bench_chart["median"].append(m["sector_median"])
                bench_chart["top"].append(m["top_quartile"])

    return render(
        request,
        "analytics/ml_hub.html",
        {
            "horizon": horizon,
            "forecast": forecast,
            "forecast_series_json": json.dumps(forecast.series),
            "anomalies": anomalies,
            "benchmark": benchmark,
            "bench_chart_json": json.dumps(bench_chart),
        },
    )


@manager_or_owner_required
@require_POST
def anomaly_review_view(request, pk):
    biz = request.business
    flag = get_object_or_404(AnomalyFlag, pk=pk, business=biz)
    decision = request.POST.get("status", "")
    if decision not in (AnomalyFlag.STATUS_VERIFIED, AnomalyFlag.STATUS_INVESTIGATING, AnomalyFlag.STATUS_PENDING):
        return JsonResponse({"ok": False, "error": "Invalid status"}, status=400)

    old_status = flag.status
    flag.status = decision
    flag.reviewed_by = request.user
    flag.reviewed_at = timezone.now()
    flag.save(update_fields=["status", "reviewed_by", "reviewed_at"])

    log_audit(
        business=biz,
        actor=request.user,
        action_type="ANOMALY_REVIEWED",
        target_model="AnomalyFlag",
        target_id=flag.id,
        summary=f"Anomaly '{flag.title}' ({biz.currency_symbol}{flag.amount}) changed {old_status} -> {decision}",
        request=request,
    )

    if request.headers.get("X-Requested-With") == "XMLHttpRequest" or request.accepts("application/json") and not request.POST.get("redirect"):
        return JsonResponse(
            {
                "ok": True,
                "id": flag.id,
                "status": flag.status,
                "status_label": flag.get_status_display(),
                "reviewed_by": request.user.friendly_name,
            }
        )

    messages.success(request, f"Updated anomaly status to '{flag.get_status_display()}'.")
    return redirect("analytics:ml_hub")
