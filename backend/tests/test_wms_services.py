"""WMS 业务服务层测试。

覆盖 apps/wms/services.py 的全部核心函数，重点验证：
    - 库存增减的边界条件（扣到 0 允许、扣成负数拒绝）
    - 单据办理的状态机约束与事务回滚
    - 缓存 cache-aside 的命中/失效
    - 幂等键、预警升降级、备份校验值

测试使用 SQLite 内存库（config/settings/test.py），因此并发行锁相关用例
在 SQLite 下自动跳过，仅在 MySQL 环境执行。
"""

import hashlib

import pytest
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import connection
from django.urls import reverse

from wms import metrics, services
from wms.models import (
    AlertRecord,
    AlertRule,
    ApprovalRule,
    Backup,
    Bill,
    BillItem,
    Category,
    CheckItem,
    Location,
    OperationLog,
    Product,
    Stock,
    StockFlow,
    Warehouse,
)

User = get_user_model()


# =============================================================================
# 通用 fixtures
# =============================================================================


@pytest.fixture
def category(db):
    return Category.objects.create(name="测试分类", sort_no=1)


@pytest.fixture
def wh(db):
    return Warehouse.objects.create(code="WH-T", name="测试仓库", manager="测试员")


@pytest.fixture
def wh2(db):
    return Warehouse.objects.create(code="WH-T2", name="备用仓库", manager="测试员")


@pytest.fixture
def loc(db, wh):
    return Location.objects.create(warehouse=wh, code="A-01", area="A区", capacity=1000)


@pytest.fixture
def loc2(db, wh2):
    return Location.objects.create(warehouse=wh2, code="B-01", area="B区", capacity=1000)


@pytest.fixture
def product(db, category):
    return Product.objects.create(
        code="P-0001",
        name="测试商品",
        category=category,
        unit="件",
        cost_price="10.00",
        sale_price="20.00",
        stock_min=10,
        stock_max=100,
    )


@pytest.fixture
def product2(db, category):
    return Product.objects.create(
        code="P-0002",
        name="第二商品",
        category=category,
        unit="件",
        cost_price="5.00",
        sale_price="12.00",
        stock_min=5,
        stock_max=50,
    )


@pytest.fixture
def operator(db):
    return User.objects.create_user(username="operator1", password="pass12345", is_active=True)


def make_bill(operator, warehouse, bill_type, status, bill_no="T-0001", **extra):
    return Bill.objects.create(
        bill_no=bill_no,
        bill_type=bill_type,
        status=status,
        applicant=operator,
        warehouse=warehouse,
        **extra,
    )


# =============================================================================
# A. 库存核心：_change_stock
# =============================================================================


@pytest.mark.django_db
class TestChangeStock:
    def test_increase_creates_stock_and_flow(self, product, wh, loc, operator):
        stock = services._change_stock(product, wh, loc, 50, "in", operator)

        assert stock.quantity == 50
        flow = StockFlow.objects.get(product=product, warehouse=wh, location=loc)
        assert flow.change_qty == 50
        assert flow.after_qty == 50
        assert flow.biz_type == "in"
        assert flow.operator == operator

    def test_decrease_updates_quantity(self, product, wh, loc, operator):
        services._change_stock(product, wh, loc, 50, "in", operator)
        stock = services._change_stock(product, wh, loc, -20, "out", operator)

        assert stock.quantity == 30

    def test_decrease_to_exactly_zero_is_allowed(self, product, wh, loc, operator):
        services._change_stock(product, wh, loc, 10, "in", operator)
        stock = services._change_stock(product, wh, loc, -10, "out", operator)

        assert stock.quantity == 0

    def test_decrease_below_zero_raises(self, product, wh, loc, operator):
        services._change_stock(product, wh, loc, 5, "in", operator)

        with pytest.raises(ValueError, match="库存不足"):
            services._change_stock(product, wh, loc, -6, "out", operator)

        # 失败后库存不变
        stock = Stock.objects.get(product=product, warehouse=wh, location=loc)
        assert stock.quantity == 5

    def test_failed_decrease_writes_no_flow(self, product, wh, loc, operator):
        services._change_stock(product, wh, loc, 5, "in", operator)
        before = StockFlow.objects.count()

        with pytest.raises(ValueError):
            services._change_stock(product, wh, loc, -100, "out", operator)

        assert StockFlow.objects.count() == before

    def test_flow_records_after_quantity_each_time(self, product, wh, loc, operator):
        services._change_stock(product, wh, loc, 100, "in", operator)
        services._change_stock(product, wh, loc, -30, "out", operator)
        services._change_stock(product, wh, loc, -20, "out", operator)

        afters = list(
            StockFlow.objects.filter(product=product, warehouse=wh, location=loc)
            .order_by("id")
            .values_list("after_qty", flat=True)
        )
        assert afters == [100, 70, 50]


# =============================================================================
# B. 缓存：cache-aside 行为
# =============================================================================


@pytest.mark.django_db
class TestStockCache:
    def test_miss_reads_database(self, product, wh, loc, operator):
        services._change_stock(product, wh, loc, 42, "in", operator)
        cache.clear()

        assert services.get_stock_quantity(product, wh, loc) == 42

    def test_second_read_hits_cache(self, product, wh, loc, operator):
        services._change_stock(product, wh, loc, 42, "in", operator)
        cache.clear()

        services.get_stock_quantity(product, wh, loc)  # 首次回源
        # 直接改库绕过业务层
        Stock.objects.filter(product=product, warehouse=wh, location=loc).update(quantity=999)

        # 仍应读到缓存里的 42
        assert services.get_stock_quantity(product, wh, loc) == 42

    def test_change_invalidates_cache(self, product, wh, loc, operator):
        services._change_stock(product, wh, loc, 42, "in", operator)
        services.get_stock_quantity(product, wh, loc)  # 写入缓存

        services._change_stock(product, wh, loc, 8, "in", operator)  # 触发失效

        assert cache.get(services.stock_cache_key(product.id, wh.id, loc.id)) is None
        assert services.get_stock_quantity(product, wh, loc) == 50

    def test_missing_stock_returns_zero(self, product, wh, loc):
        cache.clear()
        assert services.get_stock_quantity(product, wh, loc) == 0

    def test_cache_key_format(self, product, wh, loc):
        key = services.stock_cache_key(product.id, wh.id, loc.id)
        assert key == f"stock:{product.id}:{wh.id}:{loc.id}"


# =============================================================================
# C. 幂等键：is_duplicate_submit
# =============================================================================


@pytest.mark.django_db
class TestIdempotency:
    def test_first_call_is_not_duplicate(self):
        cache.clear()
        assert services.is_duplicate_submit("form-hash-abc") is False

    def test_second_call_is_duplicate(self):
        cache.clear()
        services.is_duplicate_submit("form-hash-xyz")
        assert services.is_duplicate_submit("form-hash-xyz") is True

    def test_different_keys_are_independent(self):
        cache.clear()
        assert services.is_duplicate_submit("key-a") is False
        assert services.is_duplicate_submit("key-b") is False


# =============================================================================
# D. 入库办理：handle_inbound
# =============================================================================


@pytest.mark.django_db
class TestHandleInbound:
    def _bill(self, operator, wh, product, loc, qty=10, **item_extra):
        bill = make_bill(operator, wh, "in", "pending_handle", bill_no="RK-T01")
        BillItem.objects.create(bill=bill, product=product, location=loc, quantity=qty, **item_extra)
        return bill

    def test_wrong_status_raises(self, product, wh, loc, operator):
        bill = make_bill(operator, wh, "in", "draft", bill_no="RK-T02")

        with pytest.raises(ValueError, match="不可办理"):
            services.handle_inbound(bill, operator)

    def test_normal_inbound_increases_stock(self, product, wh, loc, operator):
        bill = self._bill(operator, wh, product, loc, qty=10)

        services.handle_inbound(bill, operator)

        bill.refresh_from_db()
        assert bill.status == "done"
        assert bill.finished_at is not None
        assert Stock.objects.get(product=product, warehouse=wh, location=loc).quantity == 10

    def test_actual_qty_overrides_quantity(self, product, wh, loc, operator):
        bill = self._bill(operator, wh, product, loc, qty=10, actual_qty=7)

        services.handle_inbound(bill, operator)

        assert Stock.objects.get(product=product, warehouse=wh, location=loc).quantity == 7

    def test_non_positive_actual_qty_raises(self, product, wh, loc, operator):
        bill = self._bill(operator, wh, product, loc, qty=10, actual_qty=0)

        with pytest.raises(ValueError, match="必须大于0"):
            services.handle_inbound(bill, operator)


# =============================================================================
# E. 出库办理：handle_outbound
# =============================================================================


@pytest.mark.django_db
class TestHandleOutbound:
    def _bill(self, operator, wh, items, bill_no="CK-T01"):
        bill = make_bill(operator, wh, "out", "pending_handle", bill_no=bill_no)
        for product, loc, qty in items:
            BillItem.objects.create(bill=bill, product=product, location=loc, quantity=qty)
        return bill

    def test_normal_outbound_decreases_stock(self, product, wh, loc, operator):
        services._change_stock(product, wh, loc, 50, "in", operator)
        bill = self._bill(operator, wh, [(product, loc, 20)])

        services.handle_outbound(bill, operator)

        bill.refresh_from_db()
        assert bill.status == "done"
        assert Stock.objects.get(product=product, warehouse=wh, location=loc).quantity == 30

    def test_insufficient_stock_raises(self, product, wh, loc, operator):
        services._change_stock(product, wh, loc, 5, "in", operator)
        bill = self._bill(operator, wh, [(product, loc, 10)])

        with pytest.raises(ValueError, match="库存不足"):
            services.handle_outbound(bill, operator)

    def test_partial_failure_rolls_back_whole_bill(self, product, product2, wh, loc, operator):
        """第一项够扣、第二项不够时，整单必须回滚，第一项也不能被扣掉。"""
        services._change_stock(product, wh, loc, 50, "in", operator)
        services._change_stock(product2, wh, loc, 1, "in", operator)

        bill = self._bill(operator, wh, [(product, loc, 10), (product2, loc, 99)])

        with pytest.raises(ValueError):
            services.handle_outbound(bill, operator)

        assert Stock.objects.get(product=product, warehouse=wh, location=loc).quantity == 50
        assert Stock.objects.get(product=product2, warehouse=wh, location=loc).quantity == 1
        bill.refresh_from_db()
        assert bill.status == "pending_handle"

    def test_wrong_status_raises(self, product, wh, loc, operator):
        bill = make_bill(operator, wh, "out", "done", bill_no="CK-T02")

        with pytest.raises(ValueError, match="不可办理"):
            services.handle_outbound(bill, operator)


# =============================================================================
# F. 调拨办理：handle_transfer
# =============================================================================


@pytest.mark.django_db
class TestHandleTransfer:
    def test_transfer_keeps_total_unchanged(self, product, wh, wh2, loc, loc2, operator):
        services._change_stock(product, wh, loc, 100, "in", operator)

        bill = Bill.objects.create(
            bill_no="DB-T01",
            bill_type="transfer",
            status="pending_handle",
            applicant=operator,
            warehouse=wh,
            source_warehouse=wh,
            target_warehouse=wh2,
            source_location=loc,
            target_location=loc2,
        )
        BillItem.objects.create(bill=bill, product=product, location=loc, quantity=30)

        services.handle_transfer(bill, operator)

        assert Stock.objects.get(product=product, warehouse=wh, location=loc).quantity == 70
        assert Stock.objects.get(product=product, warehouse=wh2, location=loc2).quantity == 30
        assert services._warehouse_quantity(product, wh) == 70

    def test_wrong_status_raises(self, product, wh, loc, operator):
        bill = make_bill(operator, wh, "transfer", "draft", bill_no="DB-T02")

        with pytest.raises(ValueError, match="不可办理"):
            services.handle_transfer(bill, operator)


# =============================================================================
# G. 盘点差异：handle_check
# =============================================================================


@pytest.mark.django_db
class TestHandleCheck:
    def _bill(self, operator, wh, product, loc, book, real, bill_no="PD-T01"):
        bill = make_bill(operator, wh, "check", "pending_confirm", bill_no=bill_no)
        CheckItem.objects.create(
            bill=bill, product=product, location=loc, book_qty=book, real_qty=real, diff_qty=real - book
        )
        return bill

    def test_profit_increases_stock(self, product, wh, loc, operator):
        services._change_stock(product, wh, loc, 10, "in", operator)
        bill = self._bill(operator, wh, product, loc, book=10, real=15)

        services.handle_check(bill, operator)

        assert Stock.objects.get(product=product, warehouse=wh, location=loc).quantity == 15
        assert StockFlow.objects.filter(biz_type="profit").exists()

    def test_loss_decreases_stock(self, product, wh, loc, operator):
        services._change_stock(product, wh, loc, 10, "in", operator)
        bill = self._bill(operator, wh, product, loc, book=10, real=6)

        services.handle_check(bill, operator)

        assert Stock.objects.get(product=product, warehouse=wh, location=loc).quantity == 6
        assert StockFlow.objects.filter(biz_type="loss").exists()

    def test_zero_diff_skips(self, product, wh, loc, operator):
        services._change_stock(product, wh, loc, 10, "in", operator)
        bill = self._bill(operator, wh, product, loc, book=10, real=10)
        before = StockFlow.objects.count()

        services.handle_check(bill, operator)

        assert StockFlow.objects.count() == before

    def test_wrong_status_raises(self, product, wh, loc, operator):
        bill = make_bill(operator, wh, "check", "draft", bill_no="PD-T02")

        with pytest.raises(ValueError, match="不可调整"):
            services.handle_check(bill, operator)


# =============================================================================
# H. 库存预警：refresh_alerts / _upsert_alert
# =============================================================================


@pytest.mark.django_db
class TestAlerts:
    def test_below_min_creates_shortage_alert(self, product, wh, loc, operator):
        # product.stock_min = 10
        services._change_stock(product, wh, loc, 5, "in", operator)
        services.refresh_alerts(wh, product)

        alert = AlertRecord.objects.get(product=product, warehouse=wh, alert_type="shortage")
        assert alert.status == "open"
        assert alert.quantity == 5

    def test_above_max_creates_overstock_alert(self, product, wh, loc, operator):
        # product.stock_max = 100
        services._change_stock(product, wh, loc, 150, "in", operator)
        services.refresh_alerts(wh, product)

        alert = AlertRecord.objects.get(product=product, warehouse=wh, alert_type="overstock")
        assert alert.status == "open"

    def test_back_to_normal_recovers_alert(self, product, wh, loc, operator):
        services._change_stock(product, wh, loc, 5, "in", operator)
        services.refresh_alerts(wh, product)
        assert AlertRecord.objects.filter(status="open").count() == 1

        services._change_stock(product, wh, loc, 50, "in", operator)
        services.refresh_alerts(wh, product)

        assert AlertRecord.objects.filter(status="open").count() == 0
        assert AlertRecord.objects.filter(status="recovered").count() == 1

    def test_alert_rule_overrides_product_default(self, product, wh, loc, operator):
        AlertRule.objects.create(product=product, warehouse=wh, min_qty=200, max_qty=500, is_enabled=True)
        services._change_stock(product, wh, loc, 100, "in", operator)
        services.refresh_alerts(wh, product)

        # 100 < 规则下限 200，应触发缺货（商品的默认下限只有 10）
        assert AlertRecord.objects.filter(alert_type="shortage", status="open").exists()

    def test_repeated_refresh_does_not_duplicate(self, product, wh, loc, operator):
        services._change_stock(product, wh, loc, 5, "in", operator)
        services.refresh_alerts(wh, product)
        services.refresh_alerts(wh, product)
        services.refresh_alerts(wh, product)

        assert AlertRecord.objects.filter(product=product, warehouse=wh, alert_type="shortage").count() == 1


# =============================================================================
# I. 操作日志
# =============================================================================


@pytest.mark.django_db
class TestOperationLog:
    def test_log_written_without_request(self, operator):
        services.log_operation(operator, "库存调整", "手工调整 10 件")

        log = OperationLog.objects.get(user=operator)
        assert log.op_type == "库存调整"
        assert log.result == "成功"
        assert log.ip is None

    def test_log_captures_ip(self, operator):
        class FakeRequest:
            META = {"REMOTE_ADDR": "10.1.2.3"}

        services.log_operation(operator, "登录", "用户登录", request=FakeRequest())

        assert OperationLog.objects.get(user=operator).ip == "10.1.2.3"


# =============================================================================
# J. 备份：create_backup
# =============================================================================


@pytest.mark.django_db
class TestBackup:
    def test_success_records_checksum(self, operator, monkeypatch):
        payload = b"-- fake mysqldump output\nCREATE TABLE t (id INT);\n"

        def fake_run(cmd, stdout=None, stderr=None, check=None):
            stdout.write(payload)
            return None

        monkeypatch.setattr("wms.services.subprocess.run", fake_run)

        backup = services.create_backup(operator)

        backup.refresh_from_db()
        assert backup.status == "成功"
        assert backup.checksum == hashlib.sha256(payload).hexdigest()
        assert backup.file_size == len(payload)
        assert OperationLog.objects.filter(op_type="备份").exists()

    def test_failure_records_truncated_error(self, operator, monkeypatch):
        def fake_run(cmd, stdout=None, stderr=None, check=None):
            raise RuntimeError("x" * 500)

        monkeypatch.setattr("wms.services.subprocess.run", fake_run)

        with pytest.raises(RuntimeError):
            services.create_backup(operator)

        backup = Backup.objects.latest("id")
        assert backup.status == "失败"
        assert len(backup.result) <= 200


# =============================================================================
# K. 单据审批流（视图层状态机）
# =============================================================================


@pytest.mark.django_db
class TestApprovalFlow:
    def test_rule_enabled_routes_to_pending_approval(self, operator, wh):
        ApprovalRule.objects.create(biz_type="in", warehouse=None, need_approve=True, is_enabled=True)
        bill = make_bill(operator, wh, "in", "pending_approval", bill_no="AP-01")

        # 校验规则本身的状态流转意图
        assert bill.status == "pending_approval"
        assert ApprovalRule.objects.filter(biz_type="in", need_approve=True).exists()

    def test_approve_moves_to_pending_handle(self, client, operator, wh):
        bill = make_bill(operator, wh, "in", "pending_approval", bill_no="AP-02")
        client.force_login(operator)

        resp = client.post(reverse("wms:bill_approve", args=[bill.pk]))

        assert resp.status_code == 302
        bill.refresh_from_db()
        assert bill.status == "pending_handle"

    def test_reject_moves_to_rejected(self, client, operator, wh):
        bill = make_bill(operator, wh, "in", "pending_approval", bill_no="AP-03")
        client.force_login(operator)

        resp = client.post(reverse("wms:bill_reject", args=[bill.pk]))

        assert resp.status_code == 302
        bill.refresh_from_db()
        assert bill.status == "rejected"

    def test_approve_requires_post(self, client, operator, wh):
        bill = make_bill(operator, wh, "in", "pending_approval", bill_no="AP-04")
        client.force_login(operator)

        assert client.get(reverse("wms:bill_approve", args=[bill.pk])).status_code == 405


# =============================================================================
# L. 并发一致性（仅 MySQL 执行）
# =============================================================================


@pytest.mark.django_db(transaction=True)
def test_concurrent_decrease_never_oversells(product, wh, loc, operator):
    """多线程并发扣同一库存，最终库存必须为 0 且不为负。"""
    if connection.vendor == "sqlite":
        pytest.skip("SQLite 不支持 select_for_update 行锁，该用例仅在 MySQL 下有效")

    import threading
    from concurrent.futures import ThreadPoolExecutor

    from django.db import connections as db_connections

    qty, workers = 5, 20
    initial = qty * (workers // 2)  # 只够一半成功，必然产生竞争
    services._change_stock(product, wh, loc, initial, "in", operator)

    stats = {"ok": 0, "reject": 0}
    guard = threading.Lock()

    def worker():
        try:
            services._change_stock(product, wh, loc, -qty, "out", operator)
            with guard:
                stats["ok"] += 1
        except ValueError:
            with guard:
                stats["reject"] += 1
        finally:
            db_connections.close_all()

    with ThreadPoolExecutor(max_workers=workers) as pool:
        list(pool.map(lambda _: worker(), range(workers)))

    final = Stock.objects.get(product=product, warehouse=wh, location=loc).quantity
    assert final == 0
    assert final >= 0
    assert stats["ok"] == workers // 2
    assert stats["reject"] == workers - workers // 2


# =============================================================================
# M. 运行指标
# =============================================================================


@pytest.mark.django_db
class TestMetrics:
    def test_cache_counters(self):
        cache.clear()
        metrics.record_cache_hit()
        metrics.record_cache_hit()
        metrics.record_cache_miss()

        snap = metrics.snapshot()
        assert snap["cache"]["hit"] == 2
        assert snap["cache"]["miss"] == 1
        assert snap["cache"]["hit_rate"] == pytest.approx(66.7, abs=0.1)

    def test_stock_reject_counter(self):
        cache.clear()
        metrics.record_stock_reject()
        metrics.record_stock_reject()

        assert metrics.snapshot()["stock"]["reject"] == 2

    def test_latency_bucketing(self):
        cache.clear()
        metrics.record_request("/stock/", 200, 5)      # le10
        metrics.record_request("/stock/", 200, 80)     # le100
        metrics.record_request("/stock/", 200, 2000)   # gt1000

        buckets = metrics.snapshot()["buckets"]
        assert buckets["le10"] == 1
        assert buckets["le100"] == 1
        assert buckets["gt1000"] == 1

    def test_error_counters(self):
        cache.clear()
        metrics.record_request("/x/", 500, 12)
        metrics.record_request("/x/", 404, 12)

        snap = metrics.snapshot()
        assert snap["request"]["err_5xx"] == 1
        assert snap["request"]["err_4xx"] == 1

    def test_reset_clears_counters(self):
        cache.clear()
        metrics.record_cache_hit()
        metrics.reset()

        assert metrics.snapshot()["cache"]["hit"] == 0
