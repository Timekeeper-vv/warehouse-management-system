#!/usr/bin/env python
"""预热运行指标。

用途：监控看板（/ops/metrics/）刚打开时所有计数器都是 0，耗时分布图没有柱子。
本脚本用真实的 Django 请求栈（含中间件）跑一轮业务页面，生成指标样本，
让图表在答辩演示时一打开就是有内容的。

用法（在 backend 目录）：
    .venv/bin/python scripts/warmup_metrics.py
    .venv/bin/python scripts/warmup_metrics.py --rounds 8
"""

import argparse
import os
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.dev")

import django  # noqa: E402

django.setup()

from django.contrib.auth import get_user_model  # noqa: E402
from django.http import HttpRequest  # noqa: E402
from django.test import Client  # noqa: E402

PATHS = ["/", "/stock/", "/alerts/", "/report/", "/bills/", "/flow/", "/replenish/"]


def main():
    parser = argparse.ArgumentParser(description="预热 WMS 运行指标")
    parser.add_argument("--rounds", type=int, default=5, help="每轮访问的页面组数（默认 5）")
    parser.add_argument("--username", default="admin")
    parser.add_argument("--password", default="wms#2025")
    args = parser.parse_args()

    User = get_user_model()
    if not User.objects.filter(username=args.username).exists():
        print(f"用户 {args.username} 不存在，请先运行 seed_demo")
        return 1

    client = Client(SERVER_NAME="localhost")
    resp = client.post(
        "/en/admin/login/",
        {"username": args.username, "password": args.password},
        SERVER_NAME="localhost",
    )
    if resp.status_code not in (200, 302):
        print(f"登录失败，状态码 {resp.status_code}")
        return 1

    ok = 0
    fail = 0
    for round_idx in range(args.rounds):
        for path in PATHS:
            try:
                r = client.get(path, SERVER_NAME="localhost")
                if r.status_code < 400:
                    ok += 1
                else:
                    fail += 1
            except Exception:  # noqa: BLE001
                fail += 1

    print()
    print("=" * 56)
    print("  指标预热完成")
    print("=" * 56)
    print(f"  成功请求：{ok}    失败：{fail}")
    print(f"  总请求数：{ok + fail}（{args.rounds} 轮 × {len(PATHS)} 个页面）")
    print()
    print("  打开 http://localhost:8000/ops/metrics/ 查看实时看板")
    print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
