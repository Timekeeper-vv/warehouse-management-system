from django.contrib import admin

from .models import (
    AlertRecord,
    AlertRule,
    Apply,
    ApprovalRule,
    Backup,
    Bill,
    BillItem,
    Category,
    CheckItem,
    Dict,
    Location,
    OperationLog,
    Product,
    Stock,
    StockFlow,
    Supplier,
    UserWarehouse,
    Warehouse,
)


@admin.register(Category)
class CategoryAdmin(admin.ModelAdmin):
    list_display = ("name", "parent", "sort_no", "is_active")
    search_fields = ("name",)
    list_filter = ("is_active",)


@admin.register(Product)
class ProductAdmin(admin.ModelAdmin):
    list_display = ("code", "name", "category", "unit", "sale_price", "stock_min", "stock_max", "is_active")
    search_fields = ("code", "name")
    list_filter = ("category", "is_active")


@admin.register(Supplier)
class SupplierAdmin(admin.ModelAdmin):
    list_display = ("code", "name", "contact", "phone", "is_active")
    search_fields = ("code", "name")


@admin.register(Warehouse)
class WarehouseAdmin(admin.ModelAdmin):
    list_display = ("code", "name", "manager", "is_active")
    search_fields = ("code", "name")


@admin.register(Location)
class LocationAdmin(admin.ModelAdmin):
    list_display = ("code", "warehouse", "area", "capacity", "is_active")
    search_fields = ("code",)
    list_filter = ("warehouse", "is_active")


@admin.register(Dict)
class DictAdmin(admin.ModelAdmin):
    list_display = ("dict_type", "code", "name", "sort_no", "is_active")
    search_fields = ("dict_type", "code", "name")


@admin.register(Stock)
class StockAdmin(admin.ModelAdmin):
    list_display = ("product", "warehouse", "location", "quantity", "updated_at")
    search_fields = ("product__code", "product__name")
    list_filter = ("warehouse",)


@admin.register(StockFlow)
class StockFlowAdmin(admin.ModelAdmin):
    list_display = ("created_at", "biz_type", "product", "warehouse", "location", "change_qty", "after_qty", "operator")
    list_filter = ("biz_type", "warehouse")
    search_fields = ("product__code", "product__name")


class BillItemInline(admin.TabularInline):
    model = BillItem
    extra = 0


class CheckItemInline(admin.TabularInline):
    model = CheckItem
    extra = 0


@admin.register(Bill)
class BillAdmin(admin.ModelAdmin):
    list_display = ("bill_no", "bill_type", "status", "warehouse", "applicant", "total_amount", "created_at")
    list_filter = ("bill_type", "status", "warehouse")
    search_fields = ("bill_no",)
    inlines = [BillItemInline]


@admin.register(Apply)
class ApplyAdmin(admin.ModelAdmin):
    list_display = ("apply_no", "apply_type", "status", "applicant", "created_at")
    list_filter = ("apply_type", "status")


@admin.register(ApprovalRule)
class ApprovalRuleAdmin(admin.ModelAdmin):
    list_display = ("biz_type", "warehouse", "need_approve", "is_enabled")
    list_filter = ("biz_type", "need_approve", "is_enabled")


@admin.register(AlertRule)
class AlertRuleAdmin(admin.ModelAdmin):
    list_display = ("product", "warehouse", "min_qty", "max_qty", "is_enabled")
    list_filter = ("warehouse", "is_enabled")


@admin.register(AlertRecord)
class AlertRecordAdmin(admin.ModelAdmin):
    list_display = ("product", "warehouse", "alert_type", "quantity", "status", "created_at")
    list_filter = ("alert_type", "status", "warehouse")


@admin.register(OperationLog)
class OperationLogAdmin(admin.ModelAdmin):
    list_display = ("created_at", "user", "op_type", "content", "ip", "result")
    list_filter = ("op_type", "result")
    search_fields = ("content",)


@admin.register(Backup)
class BackupAdmin(admin.ModelAdmin):
    list_display = ("task_name", "status", "file", "file_size", "checksum", "created_at")
    list_filter = ("status",)


@admin.register(UserWarehouse)
class UserWarehouseAdmin(admin.ModelAdmin):
    list_display = ("user", "warehouse")
    list_filter = ("warehouse",)
