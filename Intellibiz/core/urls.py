from django.urls import path
from core import views

app_name = "core"

urlpatterns = [
    path("auth/login/", views.login_view, name="login"),
    path("auth/demo-login/", views.demo_login_view, name="demo_login"),
    path("auth/register/", views.register_workspace_view, name="register"),
    path("auth/logout/", views.logout_view, name="logout"),
    path("team/", views.staff_list_view, name="staff_list"),
    path("settings/", views.business_settings_view, name="settings"),
    path("audit-trail/", views.audit_log_view, name="audit_log"),
]
