import numpy as np
import pandas as pd
from django.utils import timezone
from sklearn.ensemble import IsolationForest
from sklearn.preprocessing import StandardScaler

from analytics.models import AnomalyFlag
from operations.models import FinancialEntry, SaleInvoice


def run_anomaly_detection(business) -> list[AnomalyFlag]:
    """
    Detect statistical & ML anomalies across Expenses and Completed Sales
    using IsolationForest + category-level Z-Score / IQR + duplicate detection.
    """
    records = []

    expenses = FinancialEntry.objects.filter(
        business=business, entry_type=FinancialEntry.TYPE_EXPENSE
    ).order_by("entry_date", "id")

    for exp in expenses:
        ts = timezone.localtime(exp.entry_timestamp)
        records.append(
            {
                "source_type": AnomalyFlag.SOURCE_EXPENSE,
                "source_id": exp.id,
                "title": f"{exp.title}",
                "amount": float(exp.amount),
                "category": exp.category,
                "date": exp.entry_date,
                "hour": ts.hour,
                "dow": exp.entry_date.weekday(),
            }
        )

    invoices = SaleInvoice.objects.filter(
        business=business, status=SaleInvoice.STATUS_COMPLETED
    ).order_by("invoice_date", "id")

    for inv in invoices:
        ts = timezone.localtime(inv.invoice_date)
        records.append(
            {
                "source_type": AnomalyFlag.SOURCE_SALE,
                "source_id": inv.id,
                "title": f"Invoice {inv.invoice_number} ({inv.customer_name})",
                "amount": float(inv.grand_total),
                "category": "Sales Invoice",
                "date": ts.date(),
                "hour": ts.hour,
                "dow": ts.weekday(),
            }
        )

    if len(records) < 5:
        return list(AnomalyFlag.objects.filter(business=business))

    df = pd.DataFrame(records)
    df["cat_freq"] = df.groupby("category")["category"].transform("count") / len(df)
    cat_mean = df.groupby("category")["amount"].transform("mean")
    cat_std = df.groupby("category")["amount"].transform("std").fillna(0.0)
    cat_q1 = df.groupby("category")["amount"].transform(lambda s: s.quantile(0.25))
    cat_q3 = df.groupby("category")["amount"].transform(lambda s: s.quantile(0.75))
    cat_iqr = (cat_q3 - cat_q1).clip(lower=1.0)

    df["rel_dev"] = (df["amount"] - cat_mean) / cat_mean.clip(lower=1.0)
    df["z_score"] = np.where(cat_std > 1e-6, (df["amount"] - cat_mean) / cat_std, 0.0)
    df["iqr_upper"] = cat_q3 + 1.5 * cat_iqr
    df["is_iqr_outlier"] = (df["amount"] > df["iqr_upper"]) & (df.groupby("category")["amount"].transform("count") >= 4)

    # Duplicate check: same source_type, category, date, and identical amount > 0
    dup_mask = df.duplicated(subset=["source_type", "category", "date", "amount"], keep="first")
    df["is_dup"] = dup_mask

    use_iforest = len(df) >= 15
    if use_iforest:
        feat_cols = ["amount", "cat_freq", "hour", "dow", "rel_dev"]
        X = StandardScaler().fit_transform(df[feat_cols].fillna(0.0).values)
        iso = IsolationForest(contamination=0.08, random_state=42)
        iso_preds = iso.fit_predict(X)  # -1 = outlier
        # decision_function: lower/more negative = more anomalous
        raw_scores = -iso.decision_function(X)
        min_s, max_s = float(raw_scores.min()), float(raw_scores.max())
        norm_iso = (raw_scores - min_s) / (max_s - min_s + 1e-9)
        df["iso_flag"] = iso_preds == -1
        df["iso_norm"] = norm_iso
        method_label = "IsolationForest + Category Z-Score / IQR"
    else:
        df["iso_flag"] = False
        df["iso_norm"] = 0.0
        method_label = "Category Z-Score / IQR (Cold-Start Guard)"

    cur = business.currency_symbol
    flagged_rows = []
    for idx, row in df.iterrows():
        reasons = []
        severity = float(row["iso_norm"]) * 0.55 if use_iforest else 0.0

        if row["is_dup"]:
            reasons.append("Exact duplicate amount & category on the same day (double-bill energy?)")
            severity = max(severity, 0.88)

        if abs(row["z_score"]) >= 2.2:
            ratio = (row["rel_dev"] + 1.0)
            reasons.append(
                f"{cur}{row['amount']:,.0f} in {row['category']} is {ratio:.1f}x your category average (Z={row['z_score']:.1f})"
            )
            severity = max(severity, min(0.99, 0.62 + abs(row["z_score"]) * 0.07))

        if row["is_iqr_outlier"] and abs(row["z_score"]) < 2.2:
            reasons.append(f"Exceeds upper IQR fence ({cur}{row['iqr_upper']:,.0f}) for {row['category']}")
            severity = max(severity, 0.72)

        if row["hour"] in (0, 1, 2, 3, 4) and row["source_type"] == AnomalyFlag.SOURCE_EXPENSE:
            reasons.append(f"Logged at {row['hour']:02d}:00 AM — late-night off-hours spike")
            severity = max(severity, 0.68)

        if row["iso_flag"] and not reasons:
            reasons.append(
                f"IsolationForest flagged unusual combo of amount ({cur}{row['amount']:,.0f}), timing, & category frequency"
            )
            severity = max(severity, 0.66)

        if row["iso_flag"] or abs(row["z_score"]) >= 2.2 or row["is_iqr_outlier"] or row["is_dup"]:
            flagged_rows.append((row, min(0.99, round(severity, 2)), "; ".join(reasons)))

    # Upsert flags cleanly while keeping existing manager review status intact
    for row, score, reason_text in flagged_rows:
        obj, created = AnomalyFlag.objects.get_or_create(
            business=business,
            source_type=row["source_type"],
            source_id=int(row["source_id"]),
            defaults={
                "title": row["title"][:200],
                "amount": row["amount"],
                "category": row["category"][:80],
                "anomaly_date": row["date"],
                "anomaly_score": score,
                "method_used": method_label,
                "reason": reason_text,
            },
        )
        if not created:
            obj.anomaly_score = score
            obj.method_used = method_label
            obj.reason = reason_text
            obj.save(update_fields=["anomaly_score", "method_used", "reason"])

    return list(AnomalyFlag.objects.filter(business=business).order_by("-anomaly_score", "-anomaly_date"))
