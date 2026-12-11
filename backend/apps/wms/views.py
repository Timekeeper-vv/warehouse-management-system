import json
import random
from datetime import timedelta

from django.contrib.auth.decorators import login_required
from django.db.models import Sum
from django.http import HttpResponseRedirect
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from . import services
from .models import AlertRecord, Bill, BillItem, Location, Product, Stock, StockFlow, Supplier, Warehouse


def _bill_no(prefix):
    return f"{prefix}{timezone.now():%Y%m%d%H%M%S}{random.randint(100, 999)}"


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
        "stock_count": Stock.objects.count(),
        "bill_count": Bill.objects.count(),
    }
    return render(request, "wms/dashboard.html", ctx)


@login_required
def stock_list(request):
    qs = Stock.objects.select_related("product", "warehouse", "location").all()
    product_q = request.GET.get("product", "").strip()
    warehouse_id = request.GET.get("warehouse", "")
    if product_q:
        qs = qs.filter(product__name__icontains=product_q)
    if warehouse_id:
        qs = qs.filter(warehouse_id=warehouse_id)

    rows = []
    for s in qs:
        # 走 Redis cache-aside 读取（命中缓存不查库）
        cached_qty = services.get_stock_quantity(s.product, s.warehouse, s.location)
        rows.append({"stock": s, "cached_qty": cached_qty})

    ctx = {
        "active": "stock",
        "rows": rows,
        "warehouses": Warehouse.objects.all(),
        "product_q": product_q,
        "warehouse_id": warehouse_id,
    }
    return render(request, "wms/stock_list.html", ctx)


@login_required
def alert_list(request):
    qs = AlertRecord.objects.select_related("product", "warehouse").all()
    only_open = request.GET.get("status", "") == "open"
    if only_open:
        qs = qs.filter(status="open")
    ctx = {"active": "alerts", "alerts": qs, "only_open": only_open}
    return render(request, "wms/alert_list.html", ctx)


@login_required
def report(request):
    rows = []
    for p in Product.objects.all():
        total = Stock.objects.filter(product=p).aggregate(s=Sum("quantity"))["s"] or 0
        inflow = StockFlow.objects.filter(product=p, biz_type__in=["in", "transfer_in", "profit"]).aggregate(
            s=Sum("change_qty")
        )["s"] or 0
        outflow = StockFlow.objects.filter(product=p, biz_type__in=["out", "transfer_out", "loss"]).aggregate(
            s=Sum("change_qty")
        )["s"] or 0
        rows.append({"product": p, "total": total, "inflow": inflow, "outflow": outflow})

    names = [r["product"].name for r in rows]
    totals = [r["total"] for r in rows]
    ctx = {
        "active": "report",
        "rows": rows,
        "names": json.dumps(names),
        "totals": json.dumps(totals),
    }
    return render(request, "wms/report.html", ctx)


@login_required
def bill_list(request):
    bills = Bill.objects.select_related("warehouse", "applicant").order_by("-created_at")[:100]
    ctx = {"active": "bills", "bills": bills}
    return render(request, "wms/bill_list.html", ctx)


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
                bill = Bill.objects.create(
                    bill_no=bill_no,
                    bill_type=bill_type,
                    status="pending_handle",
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
    except ValueError as e:
        services.log_operation(request.user, "办理单据", f"办理 {bill.bill_no} 失败：{e}", request, result="失败")
    return HttpResponseRedirect(reverse("wms:bill_list"))


@login_required
def backup_create(request):
    backup = services.create_backup(request.user)
    return HttpResponseRedirect(reverse("wms:bill_list"))
