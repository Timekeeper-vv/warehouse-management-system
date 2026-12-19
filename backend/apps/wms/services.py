import hashlib
import subprocess
import tempfile
import time
from datetime import datetime

from django.conf import settings
from django.core.cache import cache
from django.core.files.base import ContentFile
from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from . import metrics
from .models import (
    AlertRecord,
    Backup,
    Bill,
    BillItem,
    CheckItem,
    Location,
    OperationLog,
    Product,
    Stock,
    StockFlow,
    Warehouse,
)


# =============================================================================
# Redis 缓存 + 防重复提交
# =============================================================================


def stock_cache_key(product_id, warehouse_id, location_id):
    return f"stock:{product_id}:{warehouse_id}:{location_id}"


def invalidate_stock_cache(product, warehouse, location=None):
    """库存变化后删除相关 Redis 缓存，下次查询回源数据库。"""
    keys = []
    if location is not None:
        keys.append(stock_cache_key(product.id, warehouse.id, location.id))
    else:
        # 维度未知时清掉该商品在该仓库的所有库位缓存（用版本号更稳，此处按前缀删除）
        keys.append(f"stock:{product.id}:{warehouse.id}:*")
    for k in keys:
        if k.endswith("*"):
            # RedisCache 支持 delete_pattern，这里做保守处理：逐条删除已知库位
            for loc in Location.objects.filter(warehouse=warehouse):
                cache.delete(stock_cache_key(product.id, warehouse.id, loc.id))
        else:
            cache.delete(k)


def get_stock_quantity(product, warehouse, location):
    """读库存：先 Redis 后 MySQL（cache-aside）。"""
    key = stock_cache_key(product.id, warehouse.id, location.id)
    value = cache.get(key)
    if value is not None:
        metrics.record_cache_hit()
        return value
    metrics.record_cache_miss()
    stock = Stock.objects.filter(product=product, warehouse=warehouse, location=location).first()
    qty = stock.quantity if stock else 0
    cache.set(key, qty, timeout=300)
    return qty


def is_duplicate_submit(key, timeout=60):
    """基于 Redis 的幂等/防重复：SETNX 语义，重复 key 返回 True。"""
    redis_key = f"idem:{key}"
    return not cache.add(redis_key, "1", timeout=timeout)


def log_operation(user, op_type, content, request=None, result="成功"):
    ip = getattr(request, "META", {}).get("REMOTE_ADDR") if request else None
    OperationLog.objects.create(user=user, op_type=op_type, content=content, ip=ip, result=result)


# =============================================================================
# 库存变更（事务 + 行锁 + 流水）
# =============================================================================


def _change_stock(product, warehouse, location, change_qty, biz_type, operator, bill=None):
    """库存增减核心：select_for_update 行锁，写流水，删 Redis 缓存。"""
    with transaction.atomic():
        lock_started = time.perf_counter()
        stock, _ = Stock.objects.select_for_update().get_or_create(
            product=product, warehouse=warehouse, location=location, defaults={"quantity": 0}
        )
        # 行锁获取耗时超过 5ms 视为发生了并发等待，计入指标
        if (time.perf_counter() - lock_started) * 1000 > 5:
            metrics.record_lock_wait()
        after = stock.quantity + change_qty
        if after < 0:
            metrics.record_stock_reject()
            raise ValueError(f"库存不足：{product.name} 当前 {stock.quantity}，需扣减 {-change_qty}")
        stock.quantity = after
        stock.save(update_fields=["quantity", "updated_at"])
        StockFlow.objects.create(
            product=product,
            warehouse=warehouse,
            location=location,
            biz_type=biz_type,
            change_qty=change_qty,
            after_qty=after,
            bill=bill,
            operator=operator,
        )
        invalidate_stock_cache(product, warehouse, location)
        metrics.record_stock_change()
        return stock


def _warehouse_quantity(product, warehouse):
    return Stock.objects.filter(product=product, warehouse=warehouse).aggregate(s=Sum("quantity"))["s"] or 0


# =============================================================================
# 单据办理
# =============================================================================


def handle_inbound(bill, operator):
    """办理入库：整单事务，入库允许实际数量与申请数量不同。"""
    with transaction.atomic():
        if bill.status != "pending_handle":
            raise ValueError("当前状态不可办理入库")
        for item in bill.items.select_related("product", "location").all():
            actual = item.actual_qty if item.actual_qty is not None else item.quantity
            if actual <= 0:
                raise ValueError("实际入库数量必须大于0")
            _change_stock(item.product, bill.warehouse, item.location, actual, "in", operator, bill)
        bill.status = "done"
        bill.finished_at = timezone.now()
        bill.save(update_fields=["status", "finished_at"])
        refresh_alerts(bill.warehouse)


def handle_outbound(bill, operator):
    """办理出库：整单办理，任一明细库存不足则整单回滚（防负库存）。"""
    with transaction.atomic():
        if bill.status != "pending_handle":
            raise ValueError("当前状态不可办理出库")
        for item in bill.items.select_related("product", "location").all():
            # 先锁定并校验全部明细，再统一扣减，避免部分扣减
            stock = Stock.objects.select_for_update().filter(
                product=item.product, warehouse=bill.warehouse, location=item.location
            ).first()
            available = stock.quantity if stock else 0
            if available < item.quantity:
                metrics.record_stock_reject()
                raise ValueError(f"库存不足：{item.product.name} 可用 {available}，需 {item.quantity}")
        for item in bill.items.select_related("product", "location").all():
            _change_stock(item.product, bill.warehouse, item.location, -item.quantity, "out", operator, bill)
        bill.status = "done"
        bill.finished_at = timezone.now()
        bill.save(update_fields=["status", "finished_at"])
        refresh_alerts(bill.warehouse)


def handle_transfer(bill, operator):
    """办理调拨：来源扣减与目标增加同一事务，公司库存总量不变。"""
    with transaction.atomic():
        if bill.status != "pending_handle":
            raise ValueError("当前状态不可办理调拨")
        for item in bill.items.select_related("product").all():
            _change_stock(item.product, bill.source_warehouse, bill.source_location, -item.quantity, "transfer_out", operator, bill)
            _change_stock(item.product, bill.target_warehouse, bill.target_location, item.quantity, "transfer_in", operator, bill)
        bill.status = "done"
        bill.finished_at = timezone.now()
        bill.save(update_fields=["status", "finished_at"])
        refresh_alerts(bill.source_warehouse)
        refresh_alerts(bill.target_warehouse)


def handle_check(bill, operator):
    """办理盘点差异调整：按盘点明细差异增减库存。"""
    with transaction.atomic():
        if bill.status != "pending_confirm":
            raise ValueError("当前状态不可调整盘点差异")
        for item in bill.check_items.select_related("product", "location").all():
            if item.diff_qty == 0:
                continue
            biz_type = "profit" if item.diff_qty > 0 else "loss"
            _change_stock(item.product, bill.warehouse, item.location, item.diff_qty, biz_type, operator, bill)
        bill.status = "done"
        bill.finished_at = timezone.now()
        bill.save(update_fields=["status", "finished_at"])
        refresh_alerts(bill.warehouse)


# =============================================================================
# 库存预警
# =============================================================================


def refresh_alerts(warehouse, product=None):
    """按 商品+仓库 维度刷新预警：低于下限缺货，高于上限积压。"""
    qs = Stock.objects.filter(warehouse=warehouse)
    if product:
        qs = qs.filter(product=product)
    rows = qs.values("product").annotate(total=Sum("quantity"))
    for row in rows:
        prod = Product.objects.get(pk=row["product"])
        total = row["total"] or 0
        _upsert_alert(prod, warehouse, total)


def _upsert_alert(product, warehouse, total):
    from .models import AlertRule

    rule = AlertRule.objects.filter(product=product, warehouse=warehouse, is_enabled=True).first()
    min_qty = rule.min_qty if rule and rule.min_qty is not None else product.stock_min
    max_qty = rule.max_qty if rule and rule.max_qty is not None else product.stock_max

    if min_qty is not None and total < min_qty:
        _open_alert(product, warehouse, "shortage", total)
    elif max_qty is not None and total > max_qty:
        _open_alert(product, warehouse, "overstock", total)
    else:
        AlertRecord.objects.filter(product=product, warehouse=warehouse, status="open").update(status="recovered")


def _open_alert(product, warehouse, alert_type, quantity):
    rec, _ = AlertRecord.objects.get_or_create(
        product=product,
        warehouse=warehouse,
        alert_type=alert_type,
        status="open",
        defaults={"quantity": quantity},
    )
    if rec.quantity != quantity:
        rec.quantity = quantity
        rec.save(update_fields=["quantity", "updated_at"])


# =============================================================================
# 备份（MinIO 对象存储）
# =============================================================================


def create_backup(user):
    """用 mysqldump 生成 SQL 备份并上传到 MinIO，记录校验值。"""
    task_name = f"backup_{timezone.now().strftime('%Y%m%d_%H%M%S')}"
    with tempfile.NamedTemporaryFile(suffix=".sql", delete=False) as f:
        path = f.name
    try:
        cmd = [
            "mysqldump",
            "-h", settings.DATABASES["default"]["HOST"],
            "-P", str(settings.DATABASES["default"]["PORT"]),
            "-u", settings.DATABASES["default"]["USER"],
            f'-p{settings.DATABASES["default"]["PASSWORD"]}',
            settings.DATABASES["default"]["NAME"],
        ]
        with open(path, "wb") as out:
            subprocess.run(cmd, stdout=out, stderr=subprocess.DEVNULL, check=True)
        with open(path, "rb") as f:
            data = f.read()
            checksum = hashlib.sha256(data).hexdigest()
            backup = Backup.objects.create(task_name=task_name, status="成功", result="备份完成", checksum=checksum)
            backup.file.save(f"{task_name}.sql", ContentFile(data), save=True)
            backup.file_size = len(data)
            backup.save(update_fields=["file_size"])
        log_operation(user, "备份", f"创建备份 {task_name}")
        return backup
    except Exception as e:  # noqa: BLE001
        Backup.objects.create(task_name=task_name, status="失败", result=str(e)[:200])
        raise
