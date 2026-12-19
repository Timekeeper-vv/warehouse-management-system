from django.urls import path

from . import views

app_name = "wms"

urlpatterns = [
    # 首页 / 看板
    path("", views.dashboard, name="dashboard"),

    # 核心页面
    path("stock/", views.stock_list, name="stock_list"),
    path("alerts/", views.alert_list, name="alert_list"),
    path("report/", views.report, name="report"),
    path("flow/", views.flow_list, name="flow_list"),
    path("replenish/", views.replenish_list, name="replenish"),

    # 运行监控（运维看板）
    path("ops/metrics/", views.metrics_dashboard, name="metrics"),
    path("ops/metrics/json/", views.metrics_json, name="metrics_json"),
    path("ops/metrics/reset/", views.metrics_reset, name="metrics_reset"),

    # 业务单据
    path("bills/", views.bill_list, name="bill_list"),
    path("bills/create/", views.bill_create, name="bill_create"),
    path("bills/<int:pk>/", views.bill_detail, name="bill_detail"),
    path("bills/<int:pk>/handle/", views.bill_handle, name="bill_handle"),
    path("bills/<int:pk>/approve/", views.bill_approve, name="bill_approve"),
    path("bills/<int:pk>/reject/", views.bill_reject, name="bill_reject"),

    # 备份
    path("backup/", views.backup_create, name="backup_create"),

    # Excel 导入导出
    path("excel/stock/export/", views.excel_export_stock, name="excel_export_stock"),
    path("excel/bills/export/", views.excel_export_bills, name="excel_export_bills"),
    path("excel/products/import/", views.excel_import_products, name="excel_import_products"),
]
