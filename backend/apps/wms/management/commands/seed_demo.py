"""演示数据种子命令。

用法：
    python manage.py seed_demo                  # 增量补齐（幂等，不删数据）
    python manage.py seed_demo --reset          # 清空业务数据后重建（演示前推荐）
    python manage.py seed_demo --days 60        # 生成 60 天历史业务
    python manage.py seed_demo --products 80    # 生成 80 个商品

设计要点：
    - 流水与库存严格一致：每笔业务先改 Stock.quantity，再写 StockFlow.after_qty
    - 历史时间真实分布：单据/流水的 created_at 回填到过去 N 天的随机时刻
    - 随机种子固定，多次执行结果可复现（便于答辩演示）
"""

import random
from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from wms.models import (
    AlertRecord,
    AlertRule,
    ApprovalRule,
    Bill,
    BillItem,
    Category,
    CheckItem,
    Location,
    OperationLog,
    Product,
    Stock,
    StockFlow,
    Supplier,
    Warehouse,
)

User = get_user_model()

# =============================================================================
# 静态素材库：让造出来的数据看起来像真实企业
# =============================================================================

CATEGORY_DEFS = [
    ("电子产品", 1),
    ("办公用品", 2),
    ("日用百货", 3),
    ("服装鞋帽", 4),
    ("食品饮料", 5),
    ("五金工具", 6),
    ("包装材料", 7),
    ("清洁用品", 8),
]

# 每个分类下的商品池：(名称, 单位, 成本价, 销售价, 库存下限, 库存上限)
PRODUCT_POOL = {
    "电子产品": [
        ("智能手机", "台", "1899.00", "2599.00", 10, 120),
        ("蓝牙耳机", "副", "199.00", "399.00", 20, 200),
        ("笔记本电脑", "台", "4500.00", "5999.00", 5, 60),
        ("无线鼠标", "个", "35.00", "89.00", 30, 300),
        ("机械键盘", "个", "180.00", "359.00", 15, 150),
        ("显示器支架", "个", "88.00", "159.00", 10, 100),
        ("移动电源", "个", "65.00", "139.00", 25, 250),
        ("Type-C 数据线", "根", "8.00", "29.90", 100, 800),
    ],
    "办公用品": [
        ("中性笔", "盒", "12.00", "29.90", 50, 500),
        ("A4 复印纸", "箱", "88.00", "139.00", 20, 200),
        ("文件夹", "个", "3.50", "9.90", 80, 600),
        ("订书机", "个", "15.00", "39.90", 30, 200),
        ("白板笔", "盒", "18.00", "45.00", 40, 300),
        ("便利贴", "包", "5.00", "12.90", 60, 400),
        ("文件柜", "个", "420.00", "699.00", 5, 50),
    ],
    "日用百货": [
        ("抽纸", "提", "12.00", "19.90", 50, 500),
        ("洗衣液", "瓶", "22.00", "39.90", 40, 400),
        ("牙膏", "支", "9.00", "19.90", 60, 600),
        ("毛巾", "条", "8.50", "19.90", 50, 400),
        ("保鲜膜", "卷", "4.50", "9.90", 70, 500),
        ("收纳箱", "个", "28.00", "59.00", 20, 200),
        ("垃圾袋", "卷", "6.00", "14.90", 80, 800),
    ],
    "服装鞋帽": [
        ("工作服", "套", "85.00", "168.00", 20, 200),
        ("劳保手套", "双", "3.50", "9.90", 100, 800),
        ("安全帽", "顶", "26.00", "58.00", 30, 300),
        ("反光背心", "件", "15.00", "39.00", 40, 300),
        ("防滑工鞋", "双", "95.00", "199.00", 15, 150),
    ],
    "食品饮料": [
        ("矿泉水", "箱", "24.00", "36.00", 30, 300),
        ("速溶咖啡", "盒", "38.00", "79.00", 20, 200),
        ("饼干", "箱", "45.00", "89.00", 25, 250),
        ("纯净水", "箱", "18.00", "29.90", 40, 400),
        ("袋装茶叶", "盒", "56.00", "128.00", 15, 150),
    ],
    "五金工具": [
        ("螺丝刀套装", "套", "32.00", "69.00", 20, 200),
        ("扳手", "把", "24.00", "55.00", 25, 250),
        ("电钻", "台", "280.00", "499.00", 8, 80),
        ("卷尺", "个", "12.00", "32.00", 40, 400),
        ("工具箱", "个", "68.00", "139.00", 15, 150),
        ("焊锡丝", "卷", "35.00", "78.00", 20, 200),
    ],
    "包装材料": [
        ("纸箱小号", "个", "1.80", "4.50", 200, 2000),
        ("纸箱大号", "个", "3.50", "8.90", 150, 1500),
        ("气泡膜", "卷", "26.00", "58.00", 30, 300),
        ("封箱胶带", "卷", "4.00", "9.90", 100, 1000),
        ("缠绕膜", "卷", "32.00", "68.00", 25, 250),
        ("标签纸", "包", "12.00", "28.00", 50, 500),
    ],
    "清洁用品": [
        ("洗洁精", "瓶", "4.50", "8.90", 60, 600),
        ("消毒液", "瓶", "12.00", "28.00", 50, 500),
        ("垃圾袋", "卷", "6.00", "14.90", 80, 800),
        ("拖把", "把", "18.00", "39.90", 30, 300),
        ("抹布", "包", "8.00", "18.90", 60, 500),
        ("洗手液", "瓶", "9.50", "22.00", 50, 400),
    ],
}

SUPPLIER_DEFS = [
    ("华东电子科技有限公司", "张伟", "13800001111", "上海市浦东新区张江路 88 号"),
    ("南方日用品批发商", "刘芳", "13800002222", "广州市白云区机场路 156 号"),
    ("西部办公设备有限公司", "陈强", "13800003333", "西安市高新区科技路 32 号"),
    ("北方食品供应链", "赵敏", "13800004444", "北京市朝阳区建国路 99 号"),
    ("中原五金机电城", "孙磊", "13800005555", "郑州市二七区中原路 218 号"),
    ("东南包装材料厂", "周静", "13800006666", "杭州市余杭区工业园 12 号"),
    ("华东清洁用品公司", "吴涛", "13800007777", "苏州市工业园区星湖街 66 号"),
    ("西部服饰制造", "郑丽", "13800008888", "成都市武侯区人民南路 45 号"),
    ("南方饮料集团", "冯洋", "13800009999", "深圳市南山区科技园 8 号"),
    ("综合物资供应中心", "韩雪", "13800010000", "重庆市渝北区龙溪街道 77 号"),
]

WAREHOUSE_DEFS = [
    ("WH-01", "主仓库", "西安市雁塔区科技路 18 号", "王五"),
    ("WH-02", "分仓库", "西安市长安区西部大道 66 号", "赵六"),
    ("WH-03", "临时周转仓", "西安市高陵区物流园 B 区", "孙七"),
]

CUSTOMER_NAMES = [
    "西安国际贸易有限公司",
    "西北连锁超市",
    "长安商贸中心",
    "秦岭电子城",
    "渭水办公用品店",
    "汉中百货批发部",
]

BILL_PREFIX = {"in": "RK", "out": "CK"}


class Command(BaseCommand):
    help = "初始化演示数据：角色、用户、仓库、商品、初始库存、历史业务流水"

    def add_arguments(self, parser):
        parser.add_argument("--reset", action="store_true", help="清空业务数据后重建（演示前推荐）")
        parser.add_argument("--days", type=int, default=30, help="生成多少天的历史业务（默认 30）")
        parser.add_argument("--products", type=int, default=50, help="生成多少个商品（默认 50，上限 52）")

    def handle(self, *args, **options):
        random.seed(20251218)  # 固定种子：多次执行结果可复现

        if options["reset"]:
            self._reset()

        roles = self._ensure_roles()
        self._ensure_users(roles)
        categories = self._ensure_categories()
        suppliers = self._ensure_suppliers()
        warehouses, locations_map = self._ensure_warehouses()
        products = self._ensure_products(categories, options["products"])
        self._ensure_initial_stock(products, warehouses, locations_map)
        created = self._generate_history(products, warehouses, locations_map, suppliers, options["days"])
        self._ensure_rules(products, warehouses)
        self._make_hotspots(products, warehouses, self.wm_user)
        self._seed_open_bills(products, warehouses, suppliers, self.wm_user)
        self._refresh_alerts(warehouses)

        self._print_summary(created, len(products), len(warehouses), options["days"])

    # =========================================================================
    # 重置
    # =========================================================================

    def _reset(self):
        """按外键依赖顺序清空业务数据（保留用户与角色）。"""
        self.stdout.write(self.style.WARNING("--reset：清空业务数据…"))
        with transaction.atomic():
            StockFlow.objects.all().delete()
            CheckItem.objects.all().delete()
            BillItem.objects.all().delete()
            Bill.objects.all().delete()
            AlertRecord.objects.all().delete()
            AlertRule.objects.all().delete()
            ApprovalRule.objects.all().delete()
            OperationLog.objects.all().delete()
            Stock.objects.all().delete()
            Product.objects.all().delete()
            Location.objects.all().delete()
            Warehouse.objects.all().delete()
            Supplier.objects.all().delete()
            Category.objects.all().delete()
        self.stdout.write(self.style.SUCCESS("   业务数据已清空"))

    # =========================================================================
    # 角色与用户
    # =========================================================================

    def _ensure_roles(self):
        roles = {}
        for name in ("管理员", "仓库管理员", "采购销售人员"):
            roles[name], _ = Group.objects.get_or_create(name=name)
        return roles

    def _ensure_users(self, roles):
        def get_or_make(username, display, group):
            user, _ = User.objects.get_or_create(
                username=username,
                defaults={"name": display, "is_active": True, "is_staff": True},
            )
            user.set_password("wms#2025")
            user.is_active = True
            user.is_staff = True
            user.save()
            user.groups.set([roles[group]])
            return user

        self.wm_user = get_or_make("warehouse1", "仓库管理员-王五", "仓库管理员")
        self.sales_user = get_or_make("sales1", "采购销售-李四", "采购销售人员")
        # admin 若存在则不动密码，避免覆盖用户已改的密码
        self.admin_user = User.objects.filter(username="admin", is_superuser=True).first()
        return self.wm_user

    # =========================================================================
    # 基础资料
    # =========================================================================

    def _ensure_categories(self):
        cats = {}
        for name, sort_no in CATEGORY_DEFS:
            cats[name], _ = Category.objects.get_or_create(name=name, defaults={"sort_no": sort_no})
        return cats

    def _ensure_suppliers(self):
        suppliers = []
        for idx, (name, contact, phone, addr) in enumerate(SUPPLIER_DEFS, start=1):
            sup, _ = Supplier.objects.get_or_create(
                code=f"SUP-{idx:03d}",
                defaults={"name": name, "contact": contact, "phone": phone, "address": addr},
            )
            suppliers.append(sup)
        return suppliers

    def _ensure_warehouses(self):
        warehouses = []
        locations_map = {}
        for idx, (code, name, addr, manager) in enumerate(WAREHOUSE_DEFS, start=1):
            wh, _ = Warehouse.objects.get_or_create(
                code=code, defaults={"name": name, "address": addr, "manager": manager}
            )
            warehouses.append(wh)
            locs = []
            for area, n in (("A", 3), ("B", 2)):
                for i in range(1, n + 1):
                    loc, _ = Location.objects.get_or_create(
                        warehouse=wh,
                        code=f"{area}-{i:02d}",
                        defaults={"area": f"{area}区", "capacity": 1000, "is_active": True},
                    )
                    locs.append(loc)
            locations_map[code] = locs
        return warehouses, locations_map

    def _ensure_products(self, categories, limit):
        """从商品池里按分类轮转取前 N 个，生成 SKU-0001..N。"""
        flat = []
        cat_names = list(PRODUCT_POOL.keys())
        # 轮转取，保证各分类都有商品
        round_idx = 0
        while len(flat) < limit:
            added = False
            for cat_name in cat_names:
                pool = PRODUCT_POOL[cat_name]
                if round_idx < len(pool) and len(flat) < limit:
                    flat.append((cat_name, pool[round_idx]))
                    added = True
            if not added:
                break
            round_idx += 1

        products = []
        for idx, (cat_name, (name, unit, cost, sale, mn, mx)) in enumerate(flat, start=1):
            product, _ = Product.objects.get_or_create(
                code=f"SKU-{idx:04d}",
                defaults={
                    "name": name,
                    "category": categories[cat_name],
                    "unit": unit,
                    "spec": f"标准规格 {idx}",
                    "cost_price": Decimal(cost),
                    "sale_price": Decimal(sale),
                    "stock_min": mn,
                    "stock_max": mx,
                },
            )
            products.append(product)
        return products

    # =========================================================================
    # 初始库存
    # =========================================================================

    def _ensure_initial_stock(self, products, warehouses, locations_map):
        for product in products:
            # 每个商品在其主仓有货，约 40% 概率在第二仓也有货
            chosen = [warehouses[0]]
            if random.random() < 0.4:
                chosen.append(random.choice(warehouses[1:]))
            for wh in chosen:
                loc = random.choice(locations_map[wh.code])
                qty = random.randint(30, 400)
                Stock.objects.get_or_create(
                    product=product, warehouse=wh, location=loc, defaults={"quantity": qty}
                )

    # =========================================================================
    # 历史业务流水
    # =========================================================================

    def _generate_history(self, products, warehouses, locations_map, suppliers, days):
        """生成过去 N 天的出入库业务，同步维护库存与流水的一致。"""
        now = timezone.now()
        seq = 0
        created = 0
        operator = self.wm_user

        for day_offset in range(days, -1, -1):
            daily_count = random.randint(8, 18)
            for _ in range(daily_count):
                product = random.choice(products)
                wh = random.choice(warehouses)
                loc = random.choice(locations_map[wh.code])

                stock, _ = Stock.objects.get_or_create(
                    product=product, warehouse=wh, location=loc, defaults={"quantity": 0}
                )

                biz_type = random.choice(["in", "out"])
                if biz_type == "out" and stock.quantity <= 5:
                    biz_type = "in"  # 没货就别出了，避免负库存

                if biz_type == "out":
                    max_out = max(1, min(stock.quantity // 2, 120))
                    qty = random.randint(1, max_out) if max_out >= 1 else 1
                    change = -qty
                else:
                    qty = random.randint(10, 120)
                    change = qty

                after = stock.quantity + change
                if after < 0:
                    continue

                # 时间点：过去第 day_offset 天的随机时刻（今天只取已经过去的时段）
                if day_offset == 0:
                    elapsed_minutes = max(1, now.hour * 60 + now.minute)
                    dt = now - timedelta(minutes=random.randint(1, elapsed_minutes))
                else:
                    dt = now - timedelta(
                        days=day_offset, hours=random.randint(0, 23), minutes=random.randint(0, 59)
                    )

                stock.quantity = after
                stock.save(update_fields=["quantity", "updated_at"])

                seq += 1
                prefix = BILL_PREFIX[biz_type]
                bill_no = f"{prefix}-{dt.strftime('%Y%m%d')}-{seq:04d}"

                bill = Bill.objects.create(
                    bill_no=bill_no,
                    bill_type=biz_type,
                    status="done",
                    applicant=operator,
                    supplier=random.choice(suppliers) if biz_type == "in" else None,
                    warehouse=wh,
                    customer_name=None if biz_type == "in" else random.choice(CUSTOMER_NAMES),
                    total_amount=Decimal(product.cost_price or 0) * qty,
                    finished_at=dt,
                )
                BillItem.objects.create(
                    bill=bill,
                    product=product,
                    location=loc,
                    quantity=qty,
                    actual_qty=qty,
                    price=product.cost_price or 0,
                    amount=Decimal(product.cost_price or 0) * qty,
                )
                flow = StockFlow.objects.create(
                    product=product,
                    warehouse=wh,
                    location=loc,
                    biz_type=biz_type,
                    change_qty=change,
                    after_qty=after,
                    bill=bill,
                    operator=operator,
                )

                # 回填历史时间（created_at 是 auto_now_add，只能事后 update）
                Bill.objects.filter(pk=bill.pk).update(created_at=dt, updated_at=dt)
                StockFlow.objects.filter(pk=flow.pk).update(created_at=dt)
                created += 1

        return created

    # =========================================================================
    # 规则
    # =========================================================================

    def _ensure_rules(self, products, warehouses):
        # 审批规则：入库需审批，其余直接办理
        for biz_type in ("in", "out", "transfer", "check"):
            ApprovalRule.objects.get_or_create(
                biz_type=biz_type,
                warehouse=None,
                defaults={"need_approve": biz_type == "in", "is_enabled": True},
            )

        # 预警规则：约 30% 的商品设置独立上下限，制造缺货/积压场景
        for product in products:
            if random.random() > 0.3:
                continue
            for wh in warehouses[:2]:
                AlertRule.objects.get_or_create(
                    product=product,
                    warehouse=wh,
                    defaults={
                        "min_qty": product.stock_min,
                        "max_qty": product.stock_max,
                        "is_enabled": True,
                    },
                )

    def _seed_open_bills(self, products, warehouses, suppliers, operator):
        """造一批未完结单据。

        首页"单据状态分布"是饼图，如果所有单据都是"已完成"，饼图就只有一个
        扇区，看起来像空图。这里按真实状态机补几种中间态，让图表有分布。
        """
        specs = [
            ("draft", 2),
            ("pending_approval", 3),
            ("pending_handle", 3),
            ("pending_confirm", 1),
            ("rejected", 2),
            ("cancelled", 1),
        ]
        now = timezone.now()
        seq = 0
        for status, count in specs:
            for _ in range(count):
                seq += 1
                product = random.choice(products)
                wh = random.choice(warehouses)
                locs = list(Location.objects.filter(warehouse=wh))
                if not locs:
                    continue
                loc = random.choice(locs)
                biz_type = "in" if status in ("pending_approval", "draft") else "out"
                price = product.cost_price or 0
                bill = Bill.objects.create(
                    bill_no=f"{BILL_PREFIX[biz_type]}-{now.strftime('%m%d')}-X{seq:03d}",
                    bill_type=biz_type,
                    status=status,
                    applicant=operator,
                    supplier=random.choice(suppliers) if biz_type == "in" else None,
                    warehouse=wh,
                    customer_name=None if biz_type == "in" else random.choice(CUSTOMER_NAMES),
                    total_amount=Decimal(price) * 10,
                )
                BillItem.objects.create(
                    bill=bill,
                    product=product,
                    location=loc,
                    quantity=10,
                    price=price,
                    amount=Decimal(price) * 10,
                )

    def _make_hotspots(self, products, warehouses, operator):
        """制造 3 个"断货热点"：清空指定商品在其主仓的全部库位库存。

        通过真实的出库业务（services._change_stock）实现，因此单据、流水、
        库存三者严格一致；补货页会因此出现断货倒计时为 0 的红色紧急项。
        """
        from wms.services import _change_stock

        targets = random.sample(products, min(3, len(products)))
        now = timezone.now()
        for idx, product in enumerate(targets, start=1):
            anchor = (
                Stock.objects.filter(product=product, quantity__gt=0)
                .order_by("-quantity")
                .select_related("warehouse")
                .first()
            )
            if anchor is None:
                continue
            # 补货算法按 商品+仓库 汇总，因此必须清空该仓库内该商品的所有库位
            same_wh = list(
                Stock.objects.filter(product=product, warehouse=anchor.warehouse, quantity__gt=0)
                .select_related("location")
            )
            if not same_wh:
                continue

            total_out = sum(s.quantity for s in same_wh)
            price = product.cost_price or 0
            bill = Bill.objects.create(
                bill_no=f"CK-HOT-{now.strftime('%m%d%H%M%S')}-{idx:02d}",
                bill_type="out",
                status="done",
                applicant=operator,
                warehouse=anchor.warehouse,
                customer_name=random.choice(CUSTOMER_NAMES),
                total_amount=Decimal(price) * total_out,
                finished_at=now,
            )
            for s in same_wh:
                BillItem.objects.create(
                    bill=bill,
                    product=product,
                    location=s.location,
                    quantity=s.quantity,
                    actual_qty=s.quantity,
                    price=price,
                    amount=Decimal(price) * s.quantity,
                )
                _change_stock(product, s.warehouse, s.location, -s.quantity, "out", operator, bill)

    def _refresh_alerts(self, warehouses):
        """按当前库存重算预警，让预警页面一打开就有内容。"""
        from wms.services import refresh_alerts

        for wh in warehouses:
            refresh_alerts(wh)

    # =========================================================================
    # 输出
    # =========================================================================

    def _print_summary(self, flows, products, warehouses, days):
        self.stdout.write("")
        self.stdout.write(self.style.SUCCESS("=" * 56))
        self.stdout.write(self.style.SUCCESS("  演示数据初始化完成"))
        self.stdout.write(self.style.SUCCESS("=" * 56))
        self.stdout.write(f"  仓库：{warehouses} 个")
        self.stdout.write(f"  商品：{products} 个")
        self.stdout.write(f"  历史业务流水：{flows} 笔（覆盖 {days} 天）")
        self.stdout.write(f"  当前预警（未恢复）：{AlertRecord.objects.filter(status='open').count()} 条")
        self.stdout.write(f"  库存记录：{Stock.objects.count()} 条")
        self.stdout.write("")
        self.stdout.write("  演示账号：admin / warehouse1 / sales1")
        self.stdout.write("  密码统一：wms#2025（admin 以 .env 为准）")
        self.stdout.write("")
