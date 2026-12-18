from django.urls import path
from operations import views

app_name = "operations"

urlpatterns = [
    # Inventory
    path("inventory/", views.inventory_list_view, name="inventory_list"),
    path("inventory/save/", views.product_save_view, name="product_save"),
    path("inventory/<int:pk>/adjust/", views.stock_adjust_view, name="stock_adjust"),
    path("inventory/movements/", views.stock_movements_view, name="stock_movements"),
    path("inventory/export.csv", views.inventory_csv_export, name="inventory_export"),
    path("inventory/import/", views.inventory_csv_import, name="inventory_import"),
    # Sales & Invoicing
    path("sales/", views.invoice_list_view, name="invoice_list"),
    path("sales/pos/", views.pos_create_invoice_view, name="pos_create"),
    path("sales/<int:pk>/", views.invoice_detail_view, name="invoice_detail"),
    path("sales/<int:pk>/pdf/", views.invoice_pdf_view, name="invoice_pdf"),
    path("sales/<int:pk>/cancel/", views.invoice_cancel_view, name="invoice_cancel"),
    path("sales/export.csv", views.sales_csv_export, name="sales_export"),
    # Income & Expense Ledger
    path("ledger/", views.ledger_list_view, name="ledger_list"),
    path("ledger/<int:pk>/delete/", views.ledger_delete_view, name="ledger_delete"),
    path("ledger/export.csv", views.ledger_csv_export, name="ledger_export"),
]
