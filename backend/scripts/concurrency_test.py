#!/usr/bin/env python
"""并发一致性与超卖防护验证脚本。

用途：在答辩现场证明"并发扣库存不会超卖"，为运行监控看板生成真实指标样本。

两个模式：
    db    —— 多线程并发扣减同一库存，验证最终库存不为负（默认）
    http  —— 并发请求业务页面，生成真实的响应耗时样本

用法（在 backend 目录下执行）：
    .venv/bin/python scripts/concurrency_test.py
    .venv/bin/python scripts/concurrency_test.py --workers 40 --qty 3
    .venv/bin/python scripts/concurrency_test.py --mode http --workers 20 --rounds 10

原理：
    库存扣减走 services._change_stock()，内部使用
    transaction.atomic() + select_for_update() 行锁。
    并发时未抢到锁的线程会阻塞等待，拿到锁后重新读取最新库存再判断，
    因此不会出现"两个线程同时读到 100 都认为够扣"的经典超卖问题。
"""

import argparse
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

# 让脚本能直接 import 项目模块
BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.dev")

import django  # noqa: E402

django.setup()

from django.contrib.auth import get_user_model  # noqa: E402
from django.db import connections  # noqa: E402
from django.db.models import Sum  # noqa: E402

from wms import services  # noqa: E402
from wms.models import Stock  # noqa: E402

C_OK = "\033[32m"
C_ERR = "\033[31m"
C_WARN = "\033[33m"
C_DIM = "\033[2m"
C_RST = "\033[0m"


def banner(title):
    print()
    print("=" * 64)
    print(f"  {title}")
    print("=" * 64)


# ---------------------------------------------------------------------------
# 模式一：数据库层并发扣减（验证防超卖）
# ---------------------------------------------------------------------------


def run_db_mode(workers, qty):
    banner("并发扣减测试 · 验证库存不会超卖")

    stock = (
        Stock.objects.select_related("product", "warehouse", "location")
        .annotate()
        .order_by("-quantity")
        .first()
    )
    if stock is None:
        print(f"{C_ERR}数据库中没有库存记录，请先执行：python manage.py seed_demo --reset{C_RST}")
        return 1

    product = stock.product
    warehouse = stock.warehouse
    location = stock.location

    operator = get_user_model().objects.filter(is_superuser=True).first()
    if operator is None:
        print(f"{C_ERR}未找到管理员用户，无法执行测试{C_RST}")
        return 1

    initial = stock.quantity
    original_qty = initial
    # 为了让"被拒绝"可被观察，把库存重置到临界值：只够约一半线程成功
    critical = qty * max(1, workers // 2)
    if initial > critical:
        initial = critical
        stock.quantity = initial
        stock.save(update_fields=["quantity", "updated_at"])

    max_success = initial // qty  # 理论上最多能成功这么多次
    print(f"  商品：{product.code} {product.name}")
    print(f"  仓 库：{warehouse.code}  库位：{location.code}")
    if original_qty != initial:
        print(f"  原始库存：{original_qty}    {C_DIM}→ 已调整为临界库存 {initial}（保证能观察到并发拒绝）{C_RST}")
    print(f"  测试库存：{initial}    每次扣减：{qty}    并发线程：{workers}")
    print(f"  理论上限：最多成功 {max_success} 次，超出部分必须被拒绝")
    print()

    results = {"ok": 0, "reject": 0, "error": 0}
    lock = __import__("threading").Lock()

    def worker(_idx):
        try:
            services._change_stock(product, warehouse, location, -qty, "out", operator)
            with lock:
                results["ok"] += 1
        except ValueError:
            with lock:
                results["reject"] += 1
        except Exception as exc:  # noqa: BLE001
            with lock:
                results["error"] += 1
            print(f"  {C_ERR}异常：{exc}{C_RST}")
        finally:
            # 每个线程结束后释放自己的数据库连接，避免连接泄漏
            connections.close_all()

    with ThreadPoolExecutor(max_workers=workers) as pool:
        list(pool.map(worker, range(workers)))

    final = (
        Stock.objects.filter(product=product, warehouse=warehouse, location=location)
        .values_list("quantity", flat=True)
        .first()
    ) or 0

    expected = initial - results["ok"] * qty
    print()
    print("  测试结果")
    print("  " + "-" * 58)
    print(f"    扣减成功      : {C_OK}{results['ok']}{C_RST}")
    print(f"    库存不足被拒绝: {C_WARN}{results['reject']}{C_RST}")
    print(f"    异常          : {results['error']}")
    print(f"    最终库存      : {final}   （期望 {expected}）")
    print("  " + "-" * 58)

    passed = True
    if final < 0:
        print(f"  {C_ERR}✘ 失败：出现负库存 {final}，存在超卖！{C_RST}")
        passed = False
    if final != expected:
        print(f"  {C_ERR}✘ 失败：最终库存与期望不一致（{final} ≠ {expected}）{C_RST}")
        passed = False
    if results["ok"] > max_success:
        print(f"  {C_ERR}✘ 失败：成功次数 {results['ok']} 超过理论上限 {max_success}{C_RST}")
        passed = False

    if passed:
        print(f"  {C_OK}✔ 通过：最终库存 {final} ≥ 0，成功 {results['ok']} 次恰好用尽库存{C_RST}")
        print(f"  {C_DIM}  说明：{results['reject']} 个线程在行锁竞争后被正确拒绝，没有发生超卖{C_RST}")
    print()
    return 0 if passed else 1


# ---------------------------------------------------------------------------
# 模式二：HTTP 并发请求（为监控看板生成耗时样本）
# ---------------------------------------------------------------------------


def run_http_mode(workers, rounds, username="admin", password="wms#2025"):
    banner("HTTP 并发请求 · 生成监控看板耗时样本")

    from django.test import Client

    print(f"  并发线程：{workers}    每线程请求：{rounds} 次")
    print(f"  目标页面：/stock/  /bills/  /replenish/")
    print()

    paths = ["/stock/", "/bills/", "/replenish/"]
    stats = {"ok": 0, "fail": 0}

    def worker(idx):
        client = Client(SERVER_NAME="localhost")
        resp = client.post(
            "/en/admin/login/", {"username": username, "password": password}, SERVER_NAME="localhost"
        )
        if resp.status_code not in (200, 302):
            with __import__("threading").Lock():
                stats["fail"] += 1
            return
        for i in range(rounds):
            path = paths[(idx + i) % len(paths)]
            r = client.get(path, SERVER_NAME="localhost")
            with __import__("threading").Lock():
                if r.status_code < 400:
                    stats["ok"] += 1
                else:
                    stats["fail"] += 1
        connections.close_all()

    import time

    started = time.perf_counter()
    with ThreadPoolExecutor(max_workers=workers) as pool:
        list(pool.map(worker, range(workers)))
    elapsed = time.perf_counter() - started

    total = stats["ok"] + stats["fail"]
    print("  测试结果")
    print("  " + "-" * 58)
    print(f"    成功请求：{C_OK}{stats['ok']}{C_RST}    失败：{stats['fail']}")
    print(f"    总耗时  ：{elapsed:.2f} s")
    if elapsed > 0:
        print(f"    吞吐量  ：{total / elapsed:.1f} req/s")
    print("  " + "-" * 58)
    print(f"  {C_DIM}  提示：打开 http://localhost:8000/ops/metrics/ 查看实时指标{C_RST}")
    print()
    return 0


def main():
    parser = argparse.ArgumentParser(description="WMS 并发一致性与性能验证")
    parser.add_argument("--mode", choices=["db", "http"], default="db", help="测试模式（默认 db）")
    parser.add_argument("--workers", type=int, default=30, help="并发线程数（默认 30）")
    parser.add_argument("--qty", type=int, default=5, help="每次扣减数量（默认 5，db 模式）")
    parser.add_argument("--rounds", type=int, default=10, help="每线程请求次数（http 模式）")
    args = parser.parse_args()

    if args.mode == "db":
        return run_db_mode(args.workers, args.qty)
    return run_http_mode(args.workers, args.rounds)


if __name__ == "__main__":
    sys.exit(main())
