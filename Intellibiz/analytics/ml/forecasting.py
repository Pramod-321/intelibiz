from datetime import timedelta
import numpy as np
import pandas as pd
from django.db.models import Sum
from django.db.models.functions import TruncDate
from django.utils import timezone
from sklearn.linear_model import Ridge
from sklearn.preprocessing import StandardScaler

from analytics.models import ForecastSnapshot
from operations.models import FinancialEntry, SaleInvoice


def _build_daily_series(business):
    """Aggregate daily revenue and expenses into continuous daily Pandas Series."""
    today = timezone.localdate()

    sales_rows = (
        SaleInvoice.objects.filter(business=business, status=SaleInvoice.STATUS_COMPLETED)
        .annotate(day=TruncDate("invoice_date"))
        .values("day")
        .annotate(total=Sum("grand_total"))
        .order_by("day")
    )
    misc_income_rows = (
        FinancialEntry.objects.filter(business=business, entry_type=FinancialEntry.TYPE_INCOME)
        .values("entry_date")
        .annotate(total=Sum("amount"))
        .order_by("entry_date")
    )
    expense_rows = (
        FinancialEntry.objects.filter(business=business, entry_type=FinancialEntry.TYPE_EXPENSE)
        .values("entry_date")
        .annotate(total=Sum("amount"))
        .order_by("entry_date")
    )

    rev_map: dict = {}
    for r in sales_rows:
        if r["day"]:
            rev_map[r["day"]] = rev_map.get(r["day"], 0.0) + float(r["total"] or 0)
    for r in misc_income_rows:
        if r["entry_date"]:
            rev_map[r["entry_date"]] = rev_map.get(r["entry_date"], 0.0) + float(r["total"] or 0)

    exp_map: dict = {}
    for r in expense_rows:
        if r["entry_date"]:
            exp_map[r["entry_date"]] = exp_map.get(r["entry_date"], 0.0) + float(r["total"] or 0)

    all_dates = list(rev_map.keys()) + list(exp_map.keys())
    if not all_dates:
        idx = pd.date_range(end=today, periods=14, freq="D")
        return pd.DataFrame({"revenue": 0.0, "expense": 0.0}, index=idx)

    start_date = min(all_dates)
    end_date = max(today, max(all_dates))
    idx = pd.date_range(start=start_date, end=end_date, freq="D")

    df = pd.DataFrame(index=idx)
    df["revenue"] = [rev_map.get(d.date(), 0.0) for d in idx]
    df["expense"] = [exp_map.get(d.date(), 0.0) for d in idx]
    return df


def _forecast_single_series(series: pd.Series, horizon_days: int):
    """
    Forecast a daily Pandas Series using Ridge Regression with lag/rolling/seasonal
    features, falling back cleanly to Exponential Smoothing when < 21 days exist.
    """
    n = len(series)
    values = series.astype(float).values
    last_date = series.index[-1]
    future_dates = [last_date + timedelta(days=i + 1) for i in range(horizon_days)]

    if n < 21 or np.count_nonzero(values) < 7:
        # Cold-start Exponential Smoothing + day-of-week profile fallback
        alpha = 0.35
        level = float(values[0]) if n > 0 else 0.0
        residuals = []
        for v in values[1:]:
            residuals.append(v - level)
            level = alpha * float(v) + (1 - alpha) * level

        recent_mean = float(np.mean(values[-min(7, n):])) if n > 0 else 0.0
        base = 0.6 * level + 0.4 * recent_mean
        std_err = float(np.std(residuals)) if len(residuals) >= 3 else max(base * 0.18, 100.0)

        preds = []
        lowers = []
        uppers = []
        for step, dt in enumerate(future_dates, start=1):
            # Subtle weekend lift / weekday smoothness
            dow_factor = 1.06 if dt.dayofweek in (4, 5) else 0.98
            pred = max(0.0, base * dow_factor)
            band = 1.645 * std_err * (1.0 + 0.04 * step)
            preds.append(round(pred, 2))
            lowers.append(round(max(0.0, pred - band), 2))
            uppers.append(round(pred + band, 2))

        return preds, lowers, uppers, "Exponential Smoothing (Cold-Start Baseline)"

    # Feature engineering for Ridge Regression
    df_feat = pd.DataFrame({"y": values}, index=series.index)
    df_feat["dow"] = df_feat.index.dayofweek
    df_feat["sin_dow"] = np.sin(2 * np.pi * df_feat["dow"] / 7.0)
    df_feat["cos_dow"] = np.cos(2 * np.pi * df_feat["dow"] / 7.0)
    df_feat["month"] = df_feat.index.month
    df_feat["trend"] = np.arange(len(df_feat), dtype=float)
    df_feat["lag_1"] = df_feat["y"].shift(1)
    df_feat["lag_7"] = df_feat["y"].shift(7)
    df_feat["roll_7"] = df_feat["y"].rolling(7, min_periods=1).mean().shift(1)
    df_feat["roll_30"] = df_feat["y"].rolling(30, min_periods=1).mean().shift(1)

    train_df = df_feat.dropna().copy()
    feature_cols = ["sin_dow", "cos_dow", "month", "trend", "lag_1", "lag_7", "roll_7", "roll_30"]

    X = train_df[feature_cols].values
    y = train_df["y"].values

    scaler = StandardScaler()
    X_scaled = scaler.fit_transform(X)
    model = Ridge(alpha=3.0, random_state=42)
    model.fit(X_scaled, y)

    y_hat = model.predict(X_scaled)
    resid_std = float(np.std(y - y_hat))
    if resid_std <= 1e-6:
        resid_std = max(float(np.mean(y)) * 0.15, 50.0)

    history = list(values)
    preds = []
    lowers = []
    uppers = []
    base_trend = len(df_feat)

    for step, dt in enumerate(future_dates, start=1):
        dow = dt.dayofweek
        lag_1 = history[-1]
        lag_7 = history[-7] if len(history) >= 7 else float(np.mean(history))
        roll_7 = float(np.mean(history[-7:]))
        roll_30 = float(np.mean(history[-30:]))

        row = np.array(
            [
                [
                    np.sin(2 * np.pi * dow / 7.0),
                    np.cos(2 * np.pi * dow / 7.0),
                    float(dt.month),
                    float(base_trend + step - 1),
                    float(lag_1),
                    float(lag_7),
                    roll_7,
                    roll_30,
                ]
            ]
        )
        pred = float(model.predict(scaler.transform(row))[0])
        pred = max(0.0, pred)
        # Widen uncertainty smoothly over horizon
        band = 1.645 * resid_std * (1.0 + 0.025 * step)

        history.append(pred)
        preds.append(round(pred, 2))
        lowers.append(round(max(0.0, pred - band), 2))
        uppers.append(round(pred + band, 2))

    return preds, lowers, uppers, "Ridge Regression (Lag + Rolling + Seasonal Features)"


def run_forecast_pipeline(business, horizon_days: int = 14) -> ForecastSnapshot:
    """Execute sales & expense forecasting pipeline and persist a ForecastSnapshot."""
    horizon_days = horizon_days if horizon_days in (7, 14, 30) else 14
    daily_df = _build_daily_series(business)

    rev_preds, rev_low, rev_high, rev_model = _forecast_single_series(daily_df["revenue"], horizon_days)
    exp_preds, exp_low, exp_high, exp_model = _forecast_single_series(daily_df["expense"], horizon_days)

    hist_window = daily_df.tail(30)
    hist_labels = [d.strftime("%b %d") for d in hist_window.index]
    hist_rev = [round(float(v), 2) for v in hist_window["revenue"].values]
    hist_exp = [round(float(v), 2) for v in hist_window["expense"].values]

    last_date = daily_df.index[-1]
    fut_labels = [(last_date + timedelta(days=i + 1)).strftime("%b %d") for i in range(horizon_days)]

    proj_rev_total = round(sum(rev_preds), 2)
    proj_exp_total = round(sum(exp_preds), 2)
    proj_net_total = round(proj_rev_total - proj_exp_total, 2)

    recent_14_rev = float(daily_df["revenue"].tail(14).mean()) if len(daily_df) else 0.0
    proj_daily_rev = proj_rev_total / max(horizon_days, 1)
    delta_pct = ((proj_daily_rev - recent_14_rev) / recent_14_rev * 100.0) if recent_14_rev > 0 else 0.0

    if "Cold-Start" in rev_model:
        vibe_note = (
            "Cold-start mode active — running Exponential Smoothing until 21+ days of receipts stack up."
        )
    elif delta_pct >= 5:
        vibe_note = f"Momentum is up +{delta_pct:.1f}% vs your 14-day run rate. Stock up before shelves go ghost!"
    elif delta_pct <= -5:
        vibe_note = f"Heads up: projected daily revenue is {delta_pct:.1f}% softer than recent pace. Watch fixed burn."
    else:
        vibe_note = "Steady cruise control — projected cash flow tracks tightly with your 30-day rolling baseline."

    snapshot = ForecastSnapshot.objects.create(
        business=business,
        horizon_days=horizon_days,
        model_used=rev_model,
        summary={
            "projected_revenue": proj_rev_total,
            "projected_expense": proj_exp_total,
            "projected_net": proj_net_total,
            "avg_daily_revenue": round(proj_daily_rev, 2),
            "momentum_pct": round(delta_pct, 1),
            "history_days": len(daily_df),
            "vibe_note": vibe_note,
            "expense_model": exp_model,
        },
        series={
            "history_labels": hist_labels,
            "history_revenue": hist_rev,
            "history_expense": hist_exp,
            "forecast_labels": fut_labels,
            "forecast_revenue": rev_preds,
            "forecast_revenue_lower": rev_low,
            "forecast_revenue_upper": rev_high,
            "forecast_expense": exp_preds,
            "forecast_expense_lower": exp_low,
            "forecast_expense_upper": exp_high,
        },
    )
    return snapshot
