from django.urls import path
from analytics import views

app_name = "analytics"

urlpatterns = [
    path("", views.dashboard_view, name="dashboard"),
    path("intelligence/", views.ml_hub_view, name="ml_hub"),
    path("intelligence/anomalies/<int:pk>/review/", views.anomaly_review_view, name="anomaly_review"),
]
