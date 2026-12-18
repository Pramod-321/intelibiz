# Intellibiz — AI-Powered Unified Business Operations & Intelligence Platform

Built to spec from the **Intellibiz (MCA Semester Mini-Project Synopsis)** using **Python, Django, Scikit-learn, Pandas, NumPy, Bootstrap 5, Chart.js, and ReportLab** — wrapped in a crisp, Gen-Z neo-SaaS interface with Light / Night Grind mode.

---

## Core Modules Implemented

1. **Authentication, Multi-Tenant Isolation & RBAC (`core`)**
   - Isolated `Business` workspaces (`business=request.business`) with `TenantScopingMiddleware` preventing cross-tenant IDOR.
   - Least-privilege Role-Based Access Control: **Owner**, **Manager**, and **Staff (POS Crew)**.
   - Workspace onboarding (`/auth/register/`) + 1-click Demo Workspace switcher (`/auth/login/`).

2. **Product & Inventory Management (`operations`)**
   - SKU catalog with cost, selling price, unit, tax slab, reorder thresholds, and low-stock badges.
   - Immutable `StockMovement` ledger (`RESTOCK`, `SALE_DEDUCTION`, `MANUAL_ADJUSTMENT`, `INVOICE_CANCEL_RETURN`).
   - Bulk CSV import & export utilities.

3. **Atomic Sales & Invoicing Engine (`operations`)**
   - Multi-item POS builder with Vanilla JS live subtotal, discount %, tax %, and stock checks.
   - Server-side `transaction.atomic()` + `select_for_update()` validating stock, deducting quantities, and logging stock movements atomically.
   - Print-calibrated HTML receipts + direct PDF download (`ReportLab`) + atomic invoice cancellation with stock restoration.

4. **Income & Expense Ledger (`operations`)**
   - Categorized operational expenses & miscellaneous income with monthly/custom date-range P&L summaries, Tax Collected summary, and CSV export.

5. **Executive Dashboard & AI/ML Decision Lab (`analytics`)**
   - **Chart.js** interactive Cash Flow grouped bar charts, Expense Doughnut charts, and Forecast Confidence Band line graphs.
   - **Engine 01 — Sales & Expense Forecasting**: `Ridge` regression with lag (`lag_1`, `lag_7`), rolling means (`7d`, `30d`), and cyclical seasonality (`sin/cos` day-of-week), with Exponential Smoothing cold-start fallback (`< 21` days).
   - **Engine 02 — Transaction Anomaly Detection**: `IsolationForest` + category-level Z-Score / IQR + duplicate detection, surfacing an interactive Manager Review Queue (`Verified Legit` / `Flag Sus`).
   - **Engine 03 — Industry Benchmarking**: Normalized ratio comparison (`StandardScaler`), percentile ranks, and **Cosine Similarity** against curated MSME sector datasets (`Food & Beverage`, `Retail & Merch`, `Services & Agency`).

6. **Immutable Audit Trail (`core`)**
   - Logs invoice cancellations, manual stock overrides, product price changes, anomaly reviews, staff creation/role updates, and workspace settings edits.

---

## Quick Start (Local SQLite — Zero Setup)

```powershell
cd C:\Users\viiti\.gemini\antigravity\scratch\intellibiz
.\.venv\Scripts\python.exe manage.py migrate
.\.venv\Scripts\python.exe manage.py seed_demo
.\.venv\Scripts\python.exe manage.py runserver
```

Open `http://127.0.0.1:8000` in your browser!

### Demo Accounts (Password: `demo1234`)
- **Drip & Brew Coffee Co. (`FOOD_BEVERAGE`, `₹`)** — 90-day dataset
  - `ceo_aryan` — Owner (Full access)
  - `mgr_zara` — Manager (Inventory, Ledger, AI/ML Lab, Audit Trail)
  - `pos_kabir` — Staff (POS Billing, Invoices, Read-only Inventory)
- **PixelCraft Merch Studio (`RETAIL`, `$`)** — 45-day dataset (for verifying multi-tenant isolation)
  - `pixel_owner` — Owner

### Optional PostgreSQL Configuration
Set environment variables before running Django (`pip install psycopg[binary]`):
```powershell
$env:DB_ENGINE="postgres"
$env:DB_NAME="intellibiz"
$env:DB_USER="postgres"
$env:DB_PASSWORD="your_password"
$env:DB_HOST="localhost"
$env:DB_PORT="5432"
```

### Run Automated Test Suite
```powershell
.\.venv\Scripts\python.exe manage.py test
```
