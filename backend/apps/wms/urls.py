from django.urls import path

from . import views

app_name = "wms"

urlpatterns = [
    path("", views.dashboard, name="dashboard"),
    path("stock/", views.stock_list, name="stock_list"),
    path("alerts/", views.alert_list, name="alert_list"),
    path("report/", views.report, name="report"),
    path("bills/", views.bill_list, name="bill_list"),
    path("bills/create/", views.bill_create, name="bill_create"),
    path("bills/<int:pk>/handle/", views.bill_handle, name="bill_handle"),
    path("backup/", views.backup_create, name="backup_create"),
]
