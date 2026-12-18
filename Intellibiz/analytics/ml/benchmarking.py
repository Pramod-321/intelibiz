from datetime import timedelta
import numpy as np
from django.db.models import Avg, Sum
from django.utils import timezone
from sklearn.metrics.pairwise import cosine_similarity
from sklearn.preprocessing import StandardScaler

from analytics.models import BenchmarkSnapshot
from core.models import Business
from operations.models import FinancialEntry, Product, SaleInvoice, SaleItem

# Curated anonymized MSME peer cohorts per sector:
# Columns: [gross_margin_pct, expense_to_rev_pct, inventory_turnover, avg_invoice_value]
SECTOR_COHORTS = {
    Business.SECTOR_FOOD: {
        "label": "Food & Beverage",
        "peers": [
            [52.0, 41.0, 7.2, 320],
            [58.5, 36.0, 8.5, 410],
            [61.0, 34.0, 9.1, 460],
            [49.0, 46.5, 6.0, 280],
            [64.0, 31.0, 10.4, 520],
            [55.0, 39.0, 7.8, 375],
            [62.5, 32.5, 9.6, 490],
            [45.0, 51.0, 5.2, 240],
            [66.0, 29.0, 11.2, 560],
            [57.0, 37.5, 8.0, 390],
            [60.0, 35.0, 8.9, 445],
            [53.5, 42.0, 7.0, 340],
        ],
        "top_quartile": [63.5, 31.5, 10.0, 495],
    },
    Business.SECTOR_RETAIL: {
        "label": "Retail & Merch",
        "peers": [
            [36.0, 28.0, 4.2, 950],
            [42.0, 24.5, 5.5, 1280],
            [46.5, 22.0, 6.4, 1520],
            [31.0, 33.0, 3.3, 760],
            [48.0, 20.5, 7.1, 1750],
            [39.5, 26.0, 4.8, 1120],
            [44.0, 23.0, 6.0, 1410],
            [29.0, 35.0, 2.9, 680],
            [51.0, 19.0, 7.6, 1900],
            [40.5, 25.5, 5.1, 1200],
            [45.0, 22.5, 6.2, 1460],
            [37.5, 27.5, 4.4, 1040],
        ],
        "top_quartile": [47.5, 21.0, 6.8, 1650],
    },
    Business.SECTOR_SERVICES: {
        "label": "Services & Agency",
        "peers": [
            [62.0, 38.0, 4.0, 2400],
            [68.0, 32.0, 5.0, 3100],
            [74.0, 27.0, 6.0, 4200],
            [55.0, 44.0, 3.0, 1800],
            [78.0, 24.0, 6.5, 5100],
            [65.0, 35.0, 4.5, 2800],
            [71.0, 29.0, 5.5, 3600],
            [52.0, 48.0, 2.5, 1500],
            [80.0, 22.0, 7.0, 5600],
            [67.0, 33.0, 4.8, 3000],
            [72.5, 28.0, 5.8, 3900],
            [60.0, 39.5, 3.8, 2200],
        ],
        "top_quartile": [75.0, 26.0, 6.2, 4500],
    },
}


def run_benchmark_pipeline(business: Business) -> BenchmarkSnapshot:
    """
    Compute live financial ratios and compare against curated MSME sector datasets
    using normalized ratio scaling, percentile ranks, and Cosine Similarity.
    """
    cutoff = timezone.now() - timedelta(days=90)
    inv_qs = SaleInvoice.objects.filter(
        business=business, status=SaleInvoice.STATUS_COMPLETED, invoice_date__gte=cutoff
    )
    if not inv_qs.exists():
        inv_qs = SaleInvoice.objects.filter(business=business, status=SaleInvoice.STATUS_COMPLETED)

    sales_rev = float(inv_qs.aggregate(s=Sum("grand_total"))["s"] or 0.0)
    avg_invoice = float(inv_qs.aggregate(a=Avg("grand_total"))["a"] or 0.0)
    misc_inc = float(
        FinancialEntry.objects.filter(
            business=business, entry_type=FinancialEntry.TYPE_INCOME, entry_date__gte=cutoff.date()
        ).aggregate(s=Sum("amount"))["s"]
        or 0.0
    )
    total_revenue = sales_rev + misc_inc

    total_expenses = float(
        FinancialEntry.objects.filter(
            business=business, entry_type=FinancialEntry.TYPE_EXPENSE, entry_date__gte=cutoff.date()
        ).aggregate(s=Sum("amount"))["s"]
        or 0.0
    )

    # COGS from SaleItems
    cogs = 0.0
    for item in SaleItem.objects.filter(invoice__in=inv_qs):
        cogs += float(item.purchase_cost_snapshot) * item.quantity

    gross_margin_pct = ((sales_rev - cogs) / sales_rev * 100.0) if sales_rev > 0 else 0.0
    expense_to_rev_pct = (total_expenses / total_revenue * 100.0) if total_revenue > 0 else 0.0

    # Annualized Inventory Turnover = (COGS * 4) / current inventory valuation
    inv_val = sum(float(p.stock_value) for p in Product.objects.filter(business=business, is_active=True))
    inv_turnover = ((cogs * 4.0) / inv_val) if inv_val > 0 and cogs > 0 else 0.0

    cohort = SECTOR_COHORTS.get(business.sector, SECTOR_COHORTS[Business.SECTOR_RETAIL])
    peers = np.array(cohort["peers"], dtype=float)
    ideal = np.array(cohort["top_quartile"], dtype=float)
    biz_vec = np.array([gross_margin_pct, expense_to_rev_pct, inv_turnover, avg_invoice], dtype=float)

    # Normalized comparison & Cosine Similarity against top-quartile sector profile
    matrix = np.vstack([peers, ideal, biz_vec])
    scaled = StandardScaler().fit_transform(matrix)
    ideal_scaled = scaled[-2:-1]
    biz_scaled = scaled[-1:]

    raw_cos = float(cosine_similarity(biz_scaled, ideal_scaled)[0][0])
    # Map cosine [-1, 1] -> [0, 100] score
    similarity_score = round(max(0.0, min(100.0, (raw_cos + 1.0) * 50.0)), 1)

    # Percentile ranks (higher is better for margin, turnover, AOV; LOWER is better for expense ratio)
    pct_margin = float(np.mean(peers[:, 0] <= gross_margin_pct) * 100.0)
    pct_exp = float(np.mean(peers[:, 1] >= expense_to_rev_pct) * 100.0) if total_revenue > 0 else 50.0
    pct_turn = float(np.mean(peers[:, 2] <= inv_turnover) * 100.0)
    pct_aov = float(np.mean(peers[:, 3] <= avg_invoice) * 100.0)

    overall_pct = round(0.35 * pct_margin + 0.30 * pct_exp + 0.20 * pct_turn + 0.15 * pct_aov, 1)

    peer_medians = np.median(peers, axis=0)
    metrics_payload = {
        "gross_margin_pct": {
            "label": "Gross Profit Margin",
            "value": round(gross_margin_pct, 1),
            "sector_median": round(float(peer_medians[0]), 1),
            "top_quartile": round(float(ideal[0]), 1),
            "percentile": round(pct_margin, 0),
            "unit": "%",
        },
        "expense_to_rev_pct": {
            "label": "Expense-to-Revenue Ratio",
            "value": round(expense_to_rev_pct, 1),
            "sector_median": round(float(peer_medians[1]), 1),
            "top_quartile": round(float(ideal[1]), 1),
            "percentile": round(pct_exp, 0),
            "unit": "%",
            "lower_is_better": True,
        },
        "inventory_turnover": {
            "label": "Inventory Turnover (Ann.)",
            "value": round(inv_turnover, 2),
            "sector_median": round(float(peer_medians[2]), 2),
            "top_quartile": round(float(ideal[2]), 2),
            "percentile": round(pct_turn, 0),
            "unit": "x",
        },
        "avg_invoice_value": {
            "label": "Avg Invoice Value",
            "value": round(avg_invoice, 2),
            "sector_median": round(float(peer_medians[3]), 2),
            "top_quartile": round(float(ideal[3]), 2),
            "percentile": round(pct_aov, 0),
            "unit": business.currency_symbol,
        },
    }

    insights = []
    if pct_margin >= 65:
        insights.append(f"Gross margin ({gross_margin_pct:.1f}%) is eating — top {100 - pct_margin:.0f}% of {cohort['label']} peers.")
    elif gross_margin_pct > 0:
        insights.append(f"Gross margin ({gross_margin_pct:.1f}%) trails the {cohort['label']} median ({peer_medians[0]:.1f}%). Review SKU pricing or supplier costs.")

    if total_revenue > 0 and expense_to_rev_pct > float(peer_medians[1]):
        insights.append(f"Burn check: expense ratio is {expense_to_rev_pct:.1f}% vs sector median {peer_medians[1]:.1f}%. Trim non-core overhead.")
    elif total_revenue > 0:
        insights.append(f"Lean ops energy! Your {expense_to_rev_pct:.1f}% expense ratio beats most {cohort['label']} peers.")

    if inv_turnover < float(peer_medians[2]) and inv_val > 0:
        insights.append(f"Inventory turnover ({inv_turnover:.1f}x) is a bit sleepy — bundle slow-moving SKUs to unlock cash.")

    snapshot = BenchmarkSnapshot.objects.create(
        business=business,
        sector=cohort["label"],
        similarity_score=similarity_score,
        overall_percentile=overall_pct,
        metrics=metrics_payload,
        insights=insights or ["Keep logging sales and expenses to unlock sharper peer comparisons."],
    )
    return snapshot
