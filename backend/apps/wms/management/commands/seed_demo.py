from decimal import Decimal

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.management.base import BaseCommand

from wms.models import (
    AlertRule,
    ApprovalRule,
    Category,
    Location,
    Product,
    Stock,
    Supplier,
    Warehouse,
)

User = get_user_model()


class Command(BaseCommand):
    help = "初始化演示数据：角色、用户、基础资料、库存、规则"

    def handle(self, *args, **options):
        # 角色
        roles = {}
        for name in ("管理员", "仓库管理员", "采购销售人员"):
            roles[name], _ = Group.objects.get_or_create(name=name)

        # 演示账号（激活状态）
        wm_user, _ = User.objects.get_or_create(
            username="warehouse1",
            defaults={"name": "仓库管理员-王五", "is_active": True, "is_staff": True},
        )
        wm_user.set_password("wms#2025")
        wm_user.is_active = True
        wm_user.save()
        wm_user.groups.set([roles["仓库管理员"]])

        sales_user, _ = User.objects.get_or_create(
            username="sales1",
            defaults={"name": "采购销售-李四", "is_active": True, "is_staff": True},
        )
        sales_user.set_password("wms#2025")
        sales_user.is_active = True
        sales_user.save()
        sales_user.groups.set([roles["采购销售人员"]])

        # 商品分类
        cat_elec, _ = Category.objects.get_or_create(name="电子产品", defaults={"sort_no": 1})
        cat_daily, _ = Category.objects.get_or_create(name="日用品", defaults={"sort_no": 2})

        # 供应商
        sup_a, _ = Supplier.objects.get_or_create(
            code="SUP-001",
            defaults={"name": "华东电子科技有限公司", "contact": "张伟", "phone": "13800001111"},
        )
        sup_b, _ = Supplier.objects.get_or_create(
            code="SUP-002",
            defaults={"name": "南方日用品批发商", "contact": "刘芳", "phone": "13800002222"},
        )

        # 仓库
        wh_main, _ = Warehouse.objects.get_or_create(
            code="WH-01", defaults={"name": "主仓库", "address": "西安市雁塔区", "manager": "王五"}
        )
        wh_sub, _ = Warehouse.objects.get_or_create(
            code="WH-02", defaults={"name": "分仓库", "address": "西安市长安区", "manager": "赵六"}
        )

        # 库位
        loc_defs = [
            ("A-01", wh_main, "A区"),
            ("A-02", wh_main, "A区"),
            ("B-01", wh_main, "B区"),
            ("A-01", wh_sub, "A区"),
            ("B-01", wh_sub, "B区"),
        ]
        locations = {}
        for code, wh, area in loc_defs:
            loc, _ = Location.objects.get_or_create(
                warehouse=wh, code=code, defaults={"area": area, "capacity": 1000, "is_active": True}
            )
            locations[(wh.code, code)] = loc

        # 商品
        products = {}
        prod_defs = [
            ("SKU-0001", "智能手机", cat_elec, "台", "128G 黑色", "1899.00", "2599.00", 10, 100),
            ("SKU-0002", "蓝牙耳机", cat_elec, "副", "无线降噪", "199.00", "399.00", 20, 200),
            ("SKU-0003", "笔记本电脑", cat_elec, "台", "14寸 i7", "4500.00", "5999.00", 5, 50),
            ("SKU-0004", "抽纸", cat_daily, "提", "3层 10包", "12.00", "19.90", 50, 500),
            ("SKU-0005", "洗洁精", cat_daily, "瓶", "500ml", "4.50", "8.90", 30, 300),
        ]
        for code, name, cat, unit, spec, cost, sale, mn, mx in prod_defs:
            prod, _ = Product.objects.get_or_create(
                code=code,
                defaults={
                    "name": name,
                    "category": cat,
                    "unit": unit,
                    "spec": spec,
                    "cost_price": Decimal(cost),
                    "sale_price": Decimal(sale),
                    "stock_min": mn,
                    "stock_max": mx,
                },
            )
            products[code] = prod

        # 初始库存
        stock_defs = [
            ("SKU-0001", "WH-01", "A-01", 80),
            ("SKU-0001", "WH-02", "A-01", 30),
            ("SKU-0002", "WH-01", "A-02", 150),
            ("SKU-0003", "WH-01", "B-01", 3),
            ("SKU-0004", "WH-01", "B-01", 260),
            ("SKU-0005", "WH-02", "B-01", 90),
        ]
        for code, wh_code, loc_code, qty in stock_defs:
            Stock.objects.get_or_create(
                product=products[code],
                warehouse=wh_main if wh_code == "WH-01" else wh_sub,
                location=locations[(wh_code, loc_code)],
                defaults={"quantity": qty},
            )

        # 审批规则：入库需要审批，出库/调拨/盘点不需要
        for biz_type in ("in", "out", "transfer", "check"):
            ApprovalRule.objects.get_or_create(
                biz_type=biz_type,
                warehouse=None,
                defaults={"need_approve": biz_type == "in", "is_enabled": True},
            )

        # 预警规则：智能手机在 WH-01 的上下限
        AlertRule.objects.get_or_create(
            product=products["SKU-0001"],
            warehouse=wh_main,
            defaults={"min_qty": 20, "max_qty": 200, "is_enabled": True},
        )

        self.stdout.write(self.style.SUCCESS("演示数据初始化完成。"))
        self.stdout.write("账号：admin / warehouse1 / sales1，密码均为 wms#2025（admin 密码见 .env）")
