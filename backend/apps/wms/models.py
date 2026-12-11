from django.conf import settings
from django.db import models


# =============================================================================
# 通用选择项（与文档业务规则保持一致）
# =============================================================================

BILL_TYPE_CHOICES = [
    ("in", "入库"),
    ("out", "出库"),
    ("transfer", "调拨"),
    ("check", "盘点"),
]

BILL_STATUS_CHOICES = [
    ("draft", "草稿"),
    ("counting", "盘点中"),
    ("pending_approval", "待审批"),
    ("pending_handle", "待办理"),
    ("pending_confirm", "待确认"),
    ("rejected", "已驳回"),
    ("cancelled", "已取消"),
    ("done", "已完成"),
]

STOCK_BIZ_TYPE_CHOICES = [
    ("in", "入库"),
    ("out", "出库"),
    ("transfer_in", "调拨调入"),
    ("transfer_out", "调拨调出"),
    ("profit", "盘盈"),
    ("loss", "盘亏"),
]

APPLY_TYPE_CHOICES = [
    ("in", "入库申请"),
    ("out", "出库申请"),
]

APPLY_STATUS_CHOICES = [
    ("draft", "草稿"),
    ("pending_approval", "待审批"),
    ("approved", "已通过"),
    ("rejected", "已驳回"),
]

ALERT_TYPE_CHOICES = [
    ("shortage", "缺货预警"),
    ("overstock", "积压预警"),
]

ALERT_STATUS_CHOICES = [
    ("open", "未恢复"),
    ("recovered", "已恢复"),
]


class TimeStampedModel(models.Model):
    """公共时间戳抽象基类。"""

    created_at = models.DateTimeField("创建时间", auto_now_add=True)
    updated_at = models.DateTimeField("更新时间", auto_now=True)

    class Meta:
        abstract = True


# =============================================================================
# 基础资料
# =============================================================================


class Category(TimeStampedModel):
    """商品分类（t_category）——支持多级分类。"""

    name = models.CharField("分类名称", max_length=50)
    parent = models.ForeignKey(
        "self", verbose_name="上级分类", null=True, blank=True, on_delete=models.SET_NULL, related_name="children"
    )
    sort_no = models.IntegerField("排序号", null=True, blank=True, default=0)
    is_active = models.BooleanField("启用", default=True)

    class Meta:
        db_table = "t_category"
        verbose_name = "商品分类"
        verbose_name_plural = "商品分类"

    def __str__(self):
        return self.name


class Product(TimeStampedModel):
    """商品（t_product）。"""

    code = models.CharField("商品编码", max_length=32, unique=True)
    name = models.CharField("商品名称", max_length=100)
    category = models.ForeignKey(Category, verbose_name="所属分类", on_delete=models.PROTECT, related_name="products")
    spec = models.CharField("规格型号", max_length=50, null=True, blank=True)
    unit = models.CharField("计量单位", max_length=10, default="件")
    cost_price = models.DecimalField("成本价", max_digits=10, decimal_places=2, null=True, blank=True, default=0)
    sale_price = models.DecimalField("销售价", max_digits=10, decimal_places=2, null=True, blank=True, default=0)
    stock_min = models.IntegerField("默认库存下限", null=True, blank=True, default=0)
    stock_max = models.IntegerField("默认库存上限", null=True, blank=True, default=0)
    is_active = models.BooleanField("启用", default=True)

    class Meta:
        db_table = "t_product"
        verbose_name = "商品"
        verbose_name_plural = "商品"
        ordering = ["code"]

    def __str__(self):
        return f"{self.code} {self.name}"


class Supplier(TimeStampedModel):
    """供应商（t_supplier）。"""

    code = models.CharField("供应商编码", max_length=32, unique=True)
    name = models.CharField("供应商名称", max_length=100)
    contact = models.CharField("联系人", max_length=30, null=True, blank=True)
    phone = models.CharField("联系电话", max_length=20, null=True, blank=True)
    address = models.CharField("联系地址", max_length=200, null=True, blank=True)
    is_active = models.BooleanField("启用", default=True)

    class Meta:
        db_table = "t_supplier"
        verbose_name = "供应商"
        verbose_name_plural = "供应商"

    def __str__(self):
        return f"{self.code} {self.name}"


class Warehouse(TimeStampedModel):
    """仓库（t_warehouse）。"""

    code = models.CharField("仓库编码", max_length=32, unique=True)
    name = models.CharField("仓库名称", max_length=50)
    address = models.CharField("仓库地址", max_length=200, null=True, blank=True)
    manager = models.CharField("负责人", max_length=30, null=True, blank=True)
    is_active = models.BooleanField("启用", default=True)

    class Meta:
        db_table = "t_warehouse"
        verbose_name = "仓库"
        verbose_name_plural = "仓库"

    def __str__(self):
        return f"{self.code} {self.name}"


class Location(TimeStampedModel):
    """库位（t_location）——库位编码在同一仓库内唯一。"""

    code = models.CharField("库位编码", max_length=32)
    warehouse = models.ForeignKey(Warehouse, verbose_name="所属仓库", on_delete=models.CASCADE, related_name="locations")
    area = models.CharField("所属区域", max_length=50, null=True, blank=True)
    capacity = models.IntegerField("库位容量", null=True, blank=True)
    is_active = models.BooleanField("可用", default=True)

    class Meta:
        db_table = "t_location"
        verbose_name = "库位"
        verbose_name_plural = "库位"
        constraints = [models.UniqueConstraint(fields=["warehouse", "code"], name="uniq_location_warehouse_code")]

    def __str__(self):
        return f"{self.warehouse.code}-{self.code}"


class Dict(TimeStampedModel):
    """数据字典（t_dict）。"""

    dict_type = models.CharField("字典类型", max_length=50)
    code = models.CharField("字典编码", max_length=50)
    name = models.CharField("字典名称", max_length=50)
    sort_no = models.IntegerField("排序号", null=True, blank=True, default=0)
    is_active = models.BooleanField("启用", default=True)

    class Meta:
        db_table = "t_dict"
        verbose_name = "数据字典"
        verbose_name_plural = "数据字典"
        constraints = [models.UniqueConstraint(fields=["dict_type", "code"], name="uniq_dict_type_code")]

    def __str__(self):
        return f"{self.dict_type}.{self.code} {self.name}"


# =============================================================================
# 库存与流水
# =============================================================================


class Stock(TimeStampedModel):
    """库存（t_stock）——以 商品+仓库+库位 为基本维度。"""

    product = models.ForeignKey(Product, verbose_name="商品", on_delete=models.PROTECT, related_name="stocks")
    warehouse = models.ForeignKey(Warehouse, verbose_name="仓库", on_delete=models.PROTECT, related_name="stocks")
    location = models.ForeignKey(Location, verbose_name="库位", on_delete=models.PROTECT, related_name="stocks")
    quantity = models.IntegerField("库存数量", default=0)

    class Meta:
        db_table = "t_stock"
        verbose_name = "库存"
        verbose_name_plural = "库存"
        constraints = [
            models.UniqueConstraint(fields=["product", "warehouse", "location"], name="uniq_stock_dim"),
            models.CheckConstraint(check=models.Q(quantity__gte=0), name="stock_quantity_non_negative"),
        ]

    def __str__(self):
        return f"{self.product.code}@{self.location} = {self.quantity}"


class StockFlow(TimeStampedModel):
    """库存流水（t_stock_flow）——记录每笔库存变化。"""

    product = models.ForeignKey(Product, verbose_name="商品", on_delete=models.PROTECT, related_name="flows")
    warehouse = models.ForeignKey(Warehouse, verbose_name="仓库", on_delete=models.PROTECT, related_name="flows")
    location = models.ForeignKey(Location, verbose_name="库位", on_delete=models.PROTECT, related_name="flows")
    biz_type = models.CharField("业务类型", max_length=20, choices=STOCK_BIZ_TYPE_CHOICES)
    change_qty = models.IntegerField("变更数量")  # 正增负减
    after_qty = models.IntegerField("变更后库存数量")
    bill = models.ForeignKey("Bill", verbose_name="关联单据", null=True, blank=True, on_delete=models.SET_NULL)
    operator = models.ForeignKey(
        settings.AUTH_USER_MODEL, verbose_name="操作人", on_delete=models.PROTECT, related_name="stock_flows"
    )

    class Meta:
        db_table = "t_stock_flow"
        verbose_name = "库存流水"
        verbose_name_plural = "库存流水"
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["product", "warehouse", "created_at"], name="idx_flow_pw_created"),
            models.Index(fields=["biz_type", "created_at"], name="idx_flow_type_created"),
        ]

    def __str__(self):
        return f"{self.biz_type} {self.product.code} {self.change_qty:+d}"


# =============================================================================
# 业务单据
# =============================================================================


class Bill(TimeStampedModel):
    """业务单据（t_bill）——入库/出库/调拨/盘点 共用。"""

    bill_no = models.CharField("单据编号", max_length=32, unique=True)
    bill_type = models.CharField("单据类型", max_length=20, choices=BILL_TYPE_CHOICES)
    status = models.CharField("状态", max_length=20, choices=BILL_STATUS_CHOICES, default="draft")
    applicant = models.ForeignKey(
        settings.AUTH_USER_MODEL, verbose_name="申请人", on_delete=models.PROTECT, related_name="bills"
    )
    supplier = models.ForeignKey(
        Supplier, verbose_name="供应商", null=True, blank=True, on_delete=models.SET_NULL, related_name="bills"
    )
    warehouse = models.ForeignKey(
        Warehouse, verbose_name="业务仓库", null=True, blank=True, on_delete=models.SET_NULL, related_name="bills"
    )
    total_amount = models.DecimalField("总金额", max_digits=12, decimal_places=2, null=True, blank=True, default=0)
    customer_name = models.CharField("客户名称", max_length=64, null=True, blank=True)
    source_warehouse = models.ForeignKey(
        Warehouse,
        verbose_name="来源仓库",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="transfer_out_bills",
    )
    target_warehouse = models.ForeignKey(
        Warehouse,
        verbose_name="目标仓库",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="transfer_in_bills",
    )
    source_location = models.ForeignKey(
        Location, verbose_name="来源库位", null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    target_location = models.ForeignKey(
        Location, verbose_name="目标库位", null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    transfer_reason = models.CharField("调拨原因", max_length=200, null=True, blank=True)
    finished_at = models.DateTimeField("完成时间", null=True, blank=True)
    attachment = models.FileField("附件", upload_to="bills/%Y/%m/", null=True, blank=True)

    class Meta:
        db_table = "t_bill"
        verbose_name = "业务单据"
        verbose_name_plural = "业务单据"
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["bill_type", "status"], name="idx_bill_type_status"),
            models.Index(fields=["warehouse", "created_at"], name="idx_bill_wh_created"),
        ]

    def __str__(self):
        return f"{self.bill_no}"


class BillItem(models.Model):
    """单据明细（t_bill_item）。"""

    bill = models.ForeignKey(Bill, verbose_name="所属单据", on_delete=models.CASCADE, related_name="items")
    product = models.ForeignKey(Product, verbose_name="商品", on_delete=models.PROTECT, related_name="bill_items")
    location = models.ForeignKey(
        Location, verbose_name="库位", null=True, blank=True, on_delete=models.SET_NULL, related_name="bill_items"
    )
    quantity = models.IntegerField("申请数量")
    actual_qty = models.IntegerField("实际数量", null=True, blank=True)
    diff_note = models.CharField("差异说明", max_length=200, null=True, blank=True)
    price = models.DecimalField("单价", max_digits=10, decimal_places=2, null=True, blank=True, default=0)
    amount = models.DecimalField("金额", max_digits=12, decimal_places=2, null=True, blank=True, default=0)

    class Meta:
        db_table = "t_bill_item"
        verbose_name = "单据明细"
        verbose_name_plural = "单据明细"

    def __str__(self):
        return f"{self.bill.bill_no} / {self.product.code}"


class CheckItem(models.Model):
    """盘点明细（t_check_item）。"""

    bill = models.ForeignKey(Bill, verbose_name="盘点单", on_delete=models.CASCADE, related_name="check_items")
    product = models.ForeignKey(Product, verbose_name="商品", on_delete=models.PROTECT, related_name="check_items")
    location = models.ForeignKey(Location, verbose_name="库位", on_delete=models.PROTECT, related_name="check_items")
    book_qty = models.IntegerField("账面数量")
    real_qty = models.IntegerField("实盘数量")
    diff_qty = models.IntegerField("差异数量", default=0)
    reason = models.CharField("差异原因", max_length=200, null=True, blank=True)

    class Meta:
        db_table = "t_check_item"
        verbose_name = "盘点明细"
        verbose_name_plural = "盘点明细"

    def __str__(self):
        return f"{self.bill.bill_no} / {self.product.code}"


class Apply(TimeStampedModel):
    """申请单（t_apply）。"""

    apply_no = models.CharField("申请单号", max_length=32, unique=True)
    apply_type = models.CharField("申请类型", max_length=20, choices=APPLY_TYPE_CHOICES)
    status = models.CharField("状态", max_length=20, choices=APPLY_STATUS_CHOICES, default="draft")
    applicant = models.ForeignKey(
        settings.AUTH_USER_MODEL, verbose_name="申请人", on_delete=models.PROTECT, related_name="applies"
    )
    bill = models.ForeignKey(
        Bill, verbose_name="关联单据", null=True, blank=True, on_delete=models.SET_NULL, related_name="applies"
    )
    opinion = models.CharField("审批意见", max_length=200, null=True, blank=True)

    class Meta:
        db_table = "t_apply"
        verbose_name = "申请单"
        verbose_name_plural = "申请单"
        ordering = ["-created_at"]

    def __str__(self):
        return self.apply_no


# =============================================================================
# 系统配置与审计
# =============================================================================


class ApprovalRule(TimeStampedModel):
    """审批规则（t_approval_rule）——按 业务类型+仓库 配置。"""

    biz_type = models.CharField("业务类型", max_length=20, choices=BILL_TYPE_CHOICES)
    warehouse = models.ForeignKey(
        Warehouse, verbose_name="适用仓库", null=True, blank=True, on_delete=models.CASCADE, related_name="approval_rules"
    )
    need_approve = models.BooleanField("需要审批", default=False)
    is_enabled = models.BooleanField("是否启用", default=True)

    class Meta:
        db_table = "t_approval_rule"
        verbose_name = "审批规则"
        verbose_name_plural = "审批规则"
        constraints = [
            models.UniqueConstraint(fields=["biz_type", "warehouse"], name="uniq_approval_biztype_wh"),
        ]

    def __str__(self):
        wh = self.warehouse.code if self.warehouse else "全部仓库"
        return f"{self.get_biz_type_display()} / {wh}"


class AlertRule(TimeStampedModel):
    """预警规则（t_alert_rule）——按 商品+仓库 配置上下限。"""

    product = models.ForeignKey(Product, verbose_name="商品", on_delete=models.CASCADE, related_name="alert_rules")
    warehouse = models.ForeignKey(Warehouse, verbose_name="仓库", on_delete=models.CASCADE, related_name="alert_rules")
    min_qty = models.IntegerField("库存下限", null=True, blank=True)
    max_qty = models.IntegerField("库存上限", null=True, blank=True)
    is_enabled = models.BooleanField("是否启用", default=True)

    class Meta:
        db_table = "t_alert_rule"
        verbose_name = "预警规则"
        verbose_name_plural = "预警规则"
        constraints = [
            models.UniqueConstraint(fields=["product", "warehouse"], name="uniq_alertrule_product_wh"),
        ]

    def __str__(self):
        return f"{self.product.code}@{self.warehouse.code}"


class AlertRecord(TimeStampedModel):
    """预警记录（t_alert）。"""

    product = models.ForeignKey(Product, verbose_name="商品", on_delete=models.CASCADE, related_name="alerts")
    warehouse = models.ForeignKey(Warehouse, verbose_name="仓库", on_delete=models.CASCADE, related_name="alerts")
    alert_type = models.CharField("预警类型", max_length=20, choices=ALERT_TYPE_CHOICES)
    quantity = models.IntegerField("触发时库存数量", default=0)
    status = models.CharField("状态", max_length=20, choices=ALERT_STATUS_CHOICES, default="open")

    class Meta:
        db_table = "t_alert"
        verbose_name = "预警记录"
        verbose_name_plural = "预警记录"
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["product", "warehouse", "alert_type", "status"], name="idx_alert_pwts"),
        ]

    def __str__(self):
        return f"{self.product.code}@{self.warehouse.code} {self.get_alert_type_display()}"


class OperationLog(models.Model):
    """操作日志（t_operation_log）。"""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, verbose_name="操作人", null=True, blank=True, on_delete=models.SET_NULL, related_name="op_logs"
    )
    op_type = models.CharField("操作类型", max_length=30)
    content = models.CharField("操作内容", max_length=500)
    ip = models.CharField("客户端IP", max_length=40, null=True, blank=True)
    result = models.CharField("结果", max_length=20, null=True, blank=True, default="成功")
    created_at = models.DateTimeField("操作时间", auto_now_add=True)

    class Meta:
        db_table = "t_operation_log"
        verbose_name = "操作日志"
        verbose_name_plural = "操作日志"
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.op_type} {self.content[:50]}"


class Backup(TimeStampedModel):
    """备份记录（t_backup）——备份文件存入 MinIO。"""

    task_name = models.CharField("任务名称", max_length=50)
    file = models.FileField("备份文件", upload_to="backups/%Y/%m/", null=True, blank=True)
    file_size = models.BigIntegerField("文件大小", null=True, blank=True)
    checksum = models.CharField("校验值", max_length=64, null=True, blank=True)
    status = models.CharField("状态", max_length=20, default="成功")
    result = models.CharField("执行结果说明", max_length=200, null=True, blank=True)

    class Meta:
        db_table = "t_backup"
        verbose_name = "备份记录"
        verbose_name_plural = "备份记录"
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.task_name} ({self.status})"


class UserWarehouse(models.Model):
    """用户授权仓库（t_user_warehouse）——数据权限。"""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, verbose_name="用户", on_delete=models.CASCADE, related_name="warehouse_grants"
    )
    warehouse = models.ForeignKey(Warehouse, verbose_name="仓库", on_delete=models.CASCADE, related_name="user_grants")

    class Meta:
        db_table = "t_user_warehouse"
        verbose_name = "用户授权仓库"
        verbose_name_plural = "用户授权仓库"
        constraints = [
            models.UniqueConstraint(fields=["user", "warehouse"], name="uniq_user_warehouse"),
        ]

    def __str__(self):
        return f"{self.user} -> {self.warehouse.code}"
