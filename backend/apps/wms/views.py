import io
import json
import random
from datetime import timedelta

from django.contrib import messages
from django.contrib.admin.views.decorators import staff_member_required
from django.contrib.auth.decorators import login_required
from django.db.models import Sum
from django.http import HttpResponse, HttpResponseRedirect, JsonResponse
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_date
from django.views.decorators.http import require_POST

from openpyxl import Workbook, load_workbook

from . import metrics, services
from .models import (
    AlertRecord,
    AlertRule,
    ApprovalRule,
    Bill,
    BillItem,
    Category,
    Location,
    Product,
    Stock,
    StockFlow,
    Supplier,
    Warehouse,
)


def _bill_no(prefix):
    return f"{prefix}{timezone.now():%Y%m%d%H%M%S}{random.randint(100, 999)}"


# ---------- 首页看板 ----------
@login_required
def dashboard(request):
    wh_names = list(Warehouse.objects.values_list("name", flat=True))
    wh_totals = [
        Stock.objects.filter(warehouse__name=n).aggregate(s=Sum("quantity"))["s"] or 0 for n in wh_names
    ]
    status_labels = [s[1] for s in Bill._meta.get_field("status").choices]
    status_counts = [Bill.objects.filter(status=s[0]).count() for s in Bill._meta.get_field("status").choices]

    # 近 7 天入库/出库流水趋势
    days = []
    in_series, out_series = [], []
    today = timezone.localdate()
    for i in range(6, -1, -1):
        d = today - timedelta(days=i)
        days.append(d.strftime("%m-%d"))
        in_series.append(
            StockFlow.objects.filter(biz_type="in", created_at__date=d).aggregate(s=Sum("change_qty"))["s"] or 0
        )
        out_series.append(
            StockFlow.objects.filter(biz_type="out", created_at__date=d).aggregate(s=Sum("change_qty"))["s"] or 0
        )

    ctx = {
        "active": "dashboard",
        "wh_names": json.dumps(wh_names),
        "wh_totals": json.dumps(wh_totals),
        "status_labels": json.dumps(status_labels),
        "status_counts": json.dumps(status_counts),
        "days": json.dumps(days),
        "in_series": json.dumps(in_series),
        "out_series": json.dumps([-v for v in out_series]),
        "alert_count": AlertRecord.objects.filter(status="open").count(),
        "product_count": Product.objects.count(),
        "stock_count": Stock.objects.count(),
        "bill_count": Bill.objects.count(),
        "supplier_count": Supplier.objects.count(),
        "warehouse_count": Warehouse.objects.count(),
    }
    return render(request, "wms/dashboard.html", ctx)


# ---------- 库存查询 ----------
@login_required
def stock_list(request):
    qs = Stock.objects.select_related("product", "warehouse", "location").all()
    product_q = request.GET.get("product", "").strip()
    warehouse_id = request.GET.get("warehouse", "")
    if product_q:
        qs = qs.filter(product__name__icontains=product_q)
    if warehouse_id.isdigit():
        qs = qs.filter(warehouse_id=int(warehouse_id))
    else:
        warehouse_id = ""

    # 分页：每页 30，避免一次性渲染全部库存并对每行发一次 Redis 请求
    try:
        page = max(1, int(request.GET.get("page", 1)))
    except (TypeError, ValueError):
        page = 1
    page_size = 30
    total = qs.count()
    total_pages = max(1, (total + page_size - 1) // page_size)
    page = min(page, total_pages)

    rows = []
    for s in qs[(page - 1) * page_size : page * page_size]:
        # 走 Redis cache-aside 读取（命中缓存不查库）
        cached_qty = services.get_stock_quantity(s.product, s.warehouse, s.location)
        rows.append({"stock": s, "cached_qty": cached_qty})

    ctx = {
        "active": "stock",
        "rows": rows,
        "warehouses": Warehouse.objects.all(),
        "product_q": product_q,
        "warehouse_id": warehouse_id,
        "page": page,
        "total_pages": total_pages,
        "page_range": range(1, total_pages + 1),
        "total": total,
    }
    return render(request, "wms/stock_list.html", ctx)


# ---------- 库存预警 ----------
@login_required
def alert_list(request):
    qs = AlertRecord.objects.select_related("product", "warehouse").all()
    only_open = request.GET.get("status", "") == "open"
    if only_open:
        qs = qs.filter(status="open")
    ctx = {"active": "alerts", "alerts": qs, "only_open": only_open}
    return render(request, "wms/alert_list.html", ctx)


# ---------- 统计报表 ----------
@login_required
def report(request):
    # 三张表各做一次聚合，再在内存中按商品合并。
    # 原实现是每个商品查 3 次，50 个商品就是 150 次 SQL（典型 N+1）；现在是固定的 4 次查询。
    stock_map = dict(Stock.objects.values_list("product_id").annotate(s=Sum("quantity")))
    in_map = dict(
        StockFlow.objects.filter(biz_type__in=["in", "transfer_in", "profit"])
        .values_list("product_id")
        .annotate(s=Sum("change_qty"))
    )
    out_map = dict(
        StockFlow.objects.filter(biz_type__in=["out", "transfer_out", "loss"])
        .values_list("product_id")
        .annotate(s=Sum("change_qty"))
    )

    rows = [
        {
            "product": p,
            "total": stock_map.get(p.id) or 0,
            "inflow": in_map.get(p.id) or 0,
            "outflow": out_map.get(p.id) or 0,
        }
        for p in Product.objects.all()
    ]

    names = [r["product"].name for r in rows]
    totals = [r["total"] for r in rows]
    ctx = {
        "active": "report",
        "rows": rows,
        "names": json.dumps(names),
        "totals": json.dumps(totals),
    }
    return render(request, "wms/report.html", ctx)


# ---------- 业务单据 ----------
@login_required
def bill_list(request):
    qs = Bill.objects.select_related("warehouse", "applicant").order_by("-created_at")
    status = request.GET.get("status", "").strip()
    if status:
        qs = qs.filter(status=status)

    try:
        page = max(1, int(request.GET.get("page", 1)))
    except (TypeError, ValueError):
        page = 1
    page_size = 20
    total = qs.count()
    total_pages = max(1, (total + page_size - 1) // page_size)
    page = min(page, total_pages)
    bills = list(qs[(page - 1) * page_size : page * page_size])

    ctx = {
        "active": "bills",
        "bills": bills,
        "status": status,
        "status_choices": Bill._meta.get_field("status").choices,
        "page": page,
        "total_pages": total_pages,
        "page_range": range(1, total_pages + 1),
        "total": total,
    }
    return render(request, "wms/bill_list.html", ctx)


@login_required
def bill_detail(request, pk):
    """单据详情：表头信息 + 明细行。"""
    bill = get_object_or_404(
        Bill.objects.select_related("warehouse", "applicant", "supplier"), pk=pk
    )
    items = BillItem.objects.filter(bill=bill).select_related("product", "location")
    ctx = {"active": "bills", "bill": bill, "items": items}
    return render(request, "wms/bill_detail.html", ctx)


@login_required
def bill_create(request):
    warehouses = Warehouse.objects.filter(is_active=True)
    products = Product.objects.filter(is_active=True)
    suppliers = Supplier.objects.filter(is_active=True)
    error = None

    if request.method == "POST":
        bill_type = request.POST.get("bill_type")
        warehouse = Warehouse.objects.filter(pk=request.POST.get("warehouse")).first()
        supplier = Supplier.objects.filter(pk=request.POST.get("supplier")).first() or None
        customer_name = request.POST.get("customer_name", "").strip() or None
        product = Product.objects.filter(pk=request.POST.get("product")).first()
        location = Location.objects.filter(pk=request.POST.get("location")).first()
        quantity = request.POST.get("quantity", "").strip()
        attachment = request.FILES.get("attachment")

        try:
            quantity = int(quantity)
            assert warehouse and product and location and quantity > 0
        except (TypeError, ValueError, AssertionError):
            error = "请完整填写仓库、商品、库位和数量（数量>0）。"
        else:
            bill_no = _bill_no("IN" if bill_type == "in" else "OUT")
            # 防重复提交：同一单号只允许生成一次（Redis SETNX）
            if services.is_duplicate_submit(f"bill:{bill_no}"):
                error = "重复提交，请勿重复创建单据。"
            else:
                # 按 ApprovalRule 判断是否需要审批：精确匹配（biz_type + warehouse）优先，
                # 否则看全局规则（warehouse 为空），都没有则默认不审批直接办理
                need_approve = False
                rule = ApprovalRule.objects.filter(
                    biz_type=bill_type, warehouse=warehouse, is_enabled=True
                ).first()
                if rule:
                    need_approve = rule.need_approve
                else:
                    rule_any = ApprovalRule.objects.filter(
                        biz_type=bill_type, warehouse__isnull=True, is_enabled=True
                    ).first()
                    if rule_any:
                        need_approve = rule_any.need_approve

                bill = Bill.objects.create(
                    bill_no=bill_no,
                    bill_type=bill_type,
                    status="pending_approval" if need_approve else "pending_handle",
                    applicant=request.user,
                    warehouse=warehouse,
                    supplier=supplier,
                    customer_name=customer_name,
                    attachment=attachment,
                )
                BillItem.objects.create(
                    bill=bill,
                    product=product,
                    location=location,
                    quantity=quantity,
                    actual_qty=None,
                )
                services.log_operation(request.user, "创建单据", f"创建{bill.get_bill_type_display()} {bill_no}", request)
                status_msg = "待审批" if need_approve else "待办理"
                messages.success(request, f"单据 {bill_no} 创建成功（{status_msg}）")
                return HttpResponseRedirect(reverse("wms:bill_list"))

    ctx = {
        "active": "bills",
        "warehouses": warehouses,
        "products": products,
        "suppliers": suppliers,
        "error": error,
    }
    return render(request, "wms/bill_form.html", ctx)


@login_required
@require_POST
def bill_approve(request, pk):
    """审批通过：pending_approval → pending_handle"""
    bill = get_object_or_404(Bill, pk=pk)
    if bill.status != "pending_approval":
        messages.error(request, f"单据 {bill.bill_no} 当前状态不可审批")
    else:
        bill.status = "pending_handle"
        bill.save(update_fields=["status", "updated_at"])
        services.log_operation(request.user, "审批通过", f"通过 {bill.bill_no}", request)
        messages.success(request, f"单据 {bill.bill_no} 审批通过")
    return HttpResponseRedirect(reverse("wms:bill_list"))


@login_required
@require_POST
def bill_reject(request, pk):
    """审批驳回：pending_approval → rejected"""
    bill = get_object_or_404(Bill, pk=pk)
    opinion = request.POST.get("opinion", "").strip() or "未填写"
    if bill.status != "pending_approval":
        messages.error(request, f"单据 {bill.bill_no} 当前状态不可驳回")
    else:
        bill.status = "rejected"
        bill.save(update_fields=["status", "updated_at"])
        services.log_operation(request.user, "审批驳回", f"驳回 {bill.bill_no}：{opinion}", request)
        messages.warning(request, f"单据 {bill.bill_no} 已驳回")
    return HttpResponseRedirect(reverse("wms:bill_list"))


@login_required
@require_POST
def bill_handle(request, pk):
    bill = get_object_or_404(Bill, pk=pk)
    try:
        if bill.bill_type == "in":
            services.handle_inbound(bill, request.user)
        elif bill.bill_type == "out":
            services.handle_outbound(bill, request.user)
        else:
            raise ValueError("该单据类型暂不支持一键办理")
        services.log_operation(request.user, "办理单据", f"办理 {bill.bill_no}", request)
        messages.success(request, f"单据 {bill.bill_no} 办理成功")
    except ValueError as e:
        services.log_operation(request.user, "办理单据", f"办理 {bill.bill_no} 失败：{e}", request, result="失败")
        messages.error(request, f"办理失败：{e}")
    return HttpResponseRedirect(reverse("wms:bill_list"))


# ---------- 备份 ----------
@login_required
def backup_create(request):
    backup = services.create_backup(request.user)
    messages.success(request, f"备份完成：{backup.task_name}")
    return HttpResponseRedirect(reverse("wms:bill_list"))


# ---------- 库存流水 ----------
@login_required
def flow_list(request):
    qs = StockFlow.objects.select_related("product", "warehouse", "location", "bill", "operator").all()
    product_q = request.GET.get("product", "").strip()
    biz_type = request.GET.get("biz_type", "").strip()
    warehouse_id = request.GET.get("warehouse", "").strip()
    date_from = request.GET.get("date_from", "").strip()
    date_to = request.GET.get("date_to", "").strip()

    if product_q:
        qs = qs.filter(product__name__icontains=product_q) | qs.filter(product__code__icontains=product_q)
    if biz_type:
        qs = qs.filter(biz_type=biz_type)
    if warehouse_id.isdigit():
        qs = qs.filter(warehouse_id=int(warehouse_id))
    else:
        warehouse_id = ""
    # 日期参数先解析成 date 对象，非法格式或越界日期直接忽略，
    # 避免把脏字符串交给 ORM 触发异常（parse_date 对 2026-13-45 会抛 ValueError）
    try:
        d_from = parse_date(date_from) if date_from else None
    except ValueError:
        d_from = None
    try:
        d_to = parse_date(date_to) if date_to else None
    except ValueError:
        d_to = None
    if d_from:
        qs = qs.filter(created_at__date__gte=d_from)
    if d_to:
        qs = qs.filter(created_at__date__lte=d_to)

    # 分页：每页 30
    try:
        page = max(1, int(request.GET.get("page", 1)))
    except (TypeError, ValueError):
        page = 1
    page_size = 30
    total = qs.count()
    rows = list(qs[(page - 1) * page_size : page * page_size])
    total_pages = max(1, (total + page_size - 1) // page_size)

    ctx = {
        "active": "flow",
        "rows": rows,
        "warehouses": Warehouse.objects.all(),
        "biz_types": StockFlow._meta.get_field("biz_type").choices,
        "product_q": product_q,
        "biz_type_sel": biz_type,
        "warehouse_id": warehouse_id,
        "date_from": date_from,
        "date_to": date_to,
        "page": page,
        "total_pages": total_pages,
        "page_range": range(1, total_pages + 1),
        "total": total,
    }
    return render(request, "wms/flow_list.html", ctx)


# ---------- Excel 导出 ----------
@login_required
def excel_export_stock(request):
    """导出当前库存为 xlsx"""
    wb = Workbook()
    ws = wb.active
    ws.title = "库存明细"
    headers = ["商品编码", "商品名称", "仓库", "库位", "库存数量", "单位", "更新时间"]
    ws.append(headers)
    for s in Stock.objects.select_related("product", "warehouse", "location").all():
        ws.append([
            s.product.code,
            s.product.name,
            s.warehouse.name,
            s.location.code,
            s.quantity,
            s.product.unit,
            s.updated_at.strftime("%Y-%m-%d %H:%M"),
        ])
    for col in range(1, len(headers) + 1):
        ws.column_dimensions[chr(64 + col) if col <= 26 else "AA"].width = 18

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    resp = HttpResponse(
        buf.read(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    resp["Content-Disposition"] = f'attachment; filename="stock_{timezone.now():%Y%m%d_%H%M%S}.xlsx"'
    return resp


@login_required
def excel_export_bills(request):
    """导出业务单据列表为 xlsx"""
    wb = Workbook()
    ws = wb.active
    ws.title = "业务单据"
    headers = ["单号", "类型", "状态", "仓库", "申请人", "客户/供应商", "创建时间"]
    ws.append(headers)
    for b in Bill.objects.select_related("warehouse", "applicant", "supplier").order_by("-created_at")[:500]:
        partner = b.supplier.name if b.supplier else (b.customer_name or "")
        ws.append([
            b.bill_no,
            b.get_bill_type_display(),
            b.get_status_display(),
            b.warehouse.name if b.warehouse else "",
            b.applicant.username,
            partner,
            b.created_at.strftime("%Y-%m-%d %H:%M"),
        ])
    for col in range(1, len(headers) + 1):
        ws.column_dimensions[chr(64 + col) if col <= 26 else "AA"].width = 20

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    resp = HttpResponse(
        buf.read(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    resp["Content-Disposition"] = f'attachment; filename="bills_{timezone.now():%Y%m%d_%H%M%S}.xlsx"'
    return resp


# ---------- Excel 商品批量导入 ----------
@login_required
def excel_import_products(request):
    """上传 Excel 批量创建商品。模板列：编码、名称、分类、规格、单位、成本价、销售价、库存下限、库存上限"""
    if request.method == "GET":
        sample_headers = ["编码", "名称", "分类", "规格", "单位", "成本价", "销售价", "库存下限", "库存上限"]
        return render(
            request,
            "wms/product_import.html",
            {"active": "stock", "sample_headers": sample_headers},
        )

    file = request.FILES.get("file")
    if not file:
        messages.error(request, "请选择要上传的 Excel 文件")
        return HttpResponseRedirect(reverse("wms:excel_import_products"))

    try:
        wb = load_workbook(file, data_only=True)
        ws = wb.active
    except Exception as e:  # noqa: BLE001
        messages.error(request, f"文件解析失败：{e}")
        return HttpResponseRedirect(reverse("wms:excel_import_products"))

    created, skipped, errors = 0, 0, []
    for idx, row in enumerate(ws.iter_rows(min_row=2, values_only=True), start=2):
        if not row or not any(row):
            continue
        try:
            code = str(row[0]).strip() if row[0] else ""
            name = str(row[1]).strip() if row[1] else ""
            cat_name = str(row[2]).strip() if len(row) > 2 and row[2] else "默认分类"
            spec = str(row[3]).strip() if len(row) > 3 and row[3] else ""
            unit = str(row[4]).strip() if len(row) > 4 and row[4] else "件"
            cost_price = float(row[5]) if len(row) > 5 and row[5] else 0
            sale_price = float(row[6]) if len(row) > 6 and row[6] else 0
            stock_min = int(row[7]) if len(row) > 7 and row[7] is not None else 0
            stock_max = int(row[8]) if len(row) > 8 and row[8] is not None else 0

            if not code or not name:
                errors.append(f"第 {idx} 行：编码和名称不能为空")
                continue
            if Product.objects.filter(code=code).exists():
                skipped += 1
                continue

            cat, _ = Category.objects.get_or_create(name=cat_name)
            Product.objects.create(
                code=code,
                name=name,
                category=cat,
                spec=spec,
                unit=unit,
                cost_price=cost_price,
                sale_price=sale_price,
                stock_min=stock_min,
                stock_max=stock_max,
            )
            created += 1
        except Exception as e:  # noqa: BLE001
            errors.append(f"第 {idx} 行：{e}")

    msg = f"导入完成：新增 {created} 条"
    if skipped:
        msg += f"，跳过重复 {skipped} 条"
    if errors:
        messages.error(request, "部分行出错：" + "；".join(errors[:5]))
    messages.success(request, msg)
    return HttpResponseRedirect(reverse("wms:stock_list"))


# =============================================================================
# 运行监控（/ops/metrics）
# =============================================================================


@staff_member_required
def metrics_dashboard(request):
    """实时运行指标看板：缓存命中率、库存变更、响应耗时分布。"""
    return render(
        request,
        "wms/metrics.html",
        {"active": "metrics", "snapshot": metrics.snapshot()},
    )


@staff_member_required
def metrics_json(request):
    """指标 JSON 接口，供看板自动轮询刷新。"""
    return JsonResponse(metrics.snapshot())


@staff_member_required
@require_POST
def metrics_reset(request):
    metrics.reset()
    messages.success(request, "运行指标已重置")
    return HttpResponseRedirect(reverse("wms:metrics"))


# =============================================================================
# 智能补货建议
# =============================================================================

REPLENISH_WINDOW_DAYS = 30  # 用近 30 天出库速度估计日均消耗
REPLENISH_CYCLE_DAYS = 7    # 假设补货周期 7 天


@login_required
def replenish_list(request):
    """按 商品+仓库 维度计算补货建议。

    日均消耗   = 近 30 天出库总量 / 30
    安全库存   = 预警规则下限（无规则时回退到商品默认下限）
    建议补货量 = 日均消耗 × 补货周期 + 安全库存 - 当前库存
    断货天数   = 当前库存 / 日均消耗
    """
    since = timezone.now() - timedelta(days=REPLENISH_WINDOW_DAYS)

    # 近 30 天出库量（出库/调拨出库的 change_qty 为负数，取相反数）
    out_rows = (
        StockFlow.objects.filter(
            created_at__gte=since,
            biz_type__in=["out", "transfer_out"],
        )
        .values("product_id", "warehouse_id")
        .annotate(out_qty=Sum("change_qty"))
    )
    consumed = {}
    for row in out_rows:
        consumed[(row["product_id"], row["warehouse_id"])] = -(row["out_qty"] or 0)

    # 当前库存（按商品+仓库汇总）
    current = {}
    for row in Stock.objects.values("product_id", "warehouse_id").annotate(total=Sum("quantity")):
        current[(row["product_id"], row["warehouse_id"])] = row["total"] or 0

    # 预警规则上下限
    rules = {
        (r["product_id"], r["warehouse_id"]): r
        for r in AlertRule.objects.filter(is_enabled=True).values(
            "product_id", "warehouse_id", "min_qty", "max_qty"
        )
    }

    products = {p.id: p for p in Product.objects.all()}
    warehouses = {w.id: w for w in Warehouse.objects.all()}

    rows = []
    for (pid, wid), qty_on_hand in current.items():
        out_30 = consumed.get((pid, wid), 0)
        daily = out_30 / REPLENISH_WINDOW_DAYS
        if daily <= 0:
            continue  # 近 30 天没出库，无需补货建议

        product = products.get(pid)
        if product is None:
            continue

        rule = rules.get((pid, wid)) or {}
        safety = rule.get("min_qty")
        if safety is None:
            safety = product.stock_min or 0

        suggested = int(round(daily * REPLENISH_CYCLE_DAYS + safety - qty_on_hand))
        days_left = round(qty_on_hand / daily, 1)

        if suggested <= 0 and qty_on_hand >= safety:
            continue  # 库存充足，不列入建议

        rows.append({
            "product": product,
            "warehouse": warehouses.get(wid),
            "on_hand": qty_on_hand,
            "out_30": out_30,
            "daily": round(daily, 2),
            "safety": safety,
            "suggested": max(suggested, 0),
            "days_left": days_left,
            "urgent": days_left < REPLENISH_CYCLE_DAYS,
        })

    rows.sort(key=lambda r: r["days_left"])

    summary = {
        "count": len(rows),
        "urgent": sum(1 for r in rows if r["urgent"]),
        "total_qty": sum(r["suggested"] for r in rows),
    }

    chart = [
        {
            "name": f'{r["product"].name}@{r["warehouse"].code if r["warehouse"] else "-"}',
            "days": r["days_left"],
            "urgent": r["urgent"],
        }
        for r in rows[:10]
    ]

    return render(request, "wms/replenish.html", {
        "active": "replenish",
        "rows": rows[:60],
        "summary": summary,
        "chart": chart,
        "window_days": REPLENISH_WINDOW_DAYS,
        "cycle_days": REPLENISH_CYCLE_DAYS,
    })
