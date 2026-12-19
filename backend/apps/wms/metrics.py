"""轻量运行指标采集。

设计说明：
    指标本身存放在 Redis（即 Django cache 后端），与业务共用同一套基础设施，
    这本身就是"Redis 已在生产使用"的旁证。

    响应耗时采用 Prometheus 风格的**分桶直方图**而非保存原始样本：
        - 只用 cache.incr，零额外依赖
        - 常数级内存占用（固定 6 个桶）
        - P95 用桶上界近似，对演示而言精度完全足够

    所有写入都在 try/except 中降级：Redis 不可用时指标静默失效，
    绝不影响业务请求。
"""

from django.core.cache import cache

# 耗时桶上界（毫秒）
LATENCY_BUCKETS = [10, 50, 100, 300, 1000]
OVERFLOW_BUCKET = "gt1000"

_KEY_PREFIX = "wms:metrics:"
_KEY_TTL = 60 * 60 * 24 * 7  # 指标保留 7 天


def _incr(name, amount=1):
    """安全自增；Key 不存在时先置 0 再自增。"""
    try:
        key = f"{_KEY_PREFIX}{name}"
        cache.add(key, 0, timeout=_KEY_TTL)
        cache.incr(key, amount)
    except Exception:  # noqa: BLE001 —— 指标失败绝不能影响业务
        pass


def _get(name, default=0):
    try:
        value = cache.get(f"{_KEY_PREFIX}{name}")
        return default if value is None else value
    except Exception:  # noqa: BLE001
        return default


def _bucket_of(ms):
    for bound in LATENCY_BUCKETS:
        if ms <= bound:
            return f"le{bound}"
    return OVERFLOW_BUCKET


# =============================================================================
# 埋点入口
# =============================================================================


def record_cache_hit():
    _incr("cache_hit")


def record_cache_miss():
    _incr("cache_miss")


def record_stock_change():
    _incr("stock_change")


def record_stock_reject():
    """库存不足被拒绝的次数（防超卖生效的证据）。"""
    _incr("stock_reject")


def record_lock_wait():
    """库存行锁发生等待/竞争的次数。"""
    _incr("lock_wait")


def record_request(path, status_code, elapsed_ms):
    """记录一次 HTTP 请求。"""
    _incr("req_total")
    _incr("req_ms_total", int(elapsed_ms))
    _incr(f"lat_{_bucket_of(elapsed_ms)}")
    if status_code >= 500:
        _incr("req_5xx")
    elif status_code >= 400:
        _incr("req_4xx")
    # 记录最慢的路径（用于排查）
    if elapsed_ms > 500:
        _incr(f"slow_{path.replace('/', '_') or '_root'}")


# =============================================================================
# 快照
# =============================================================================


def _percentile_from_buckets(buckets, total, pct):
    """用桶计数近似计算分位数，返回毫秒或 None。"""
    if total <= 0:
        return None
    target = total * pct
    cumulative = 0
    for bound in LATENCY_BUCKETS:
        cumulative += buckets.get(f"le{bound}", 0)
        if cumulative >= target:
            return bound
    return LATENCY_BUCKETS[-1] * 2  # 落在溢出桶，用 2 倍上界近似


def snapshot():
    """返回当前指标快照，供 /ops/metrics 页面与 JSON 接口使用。"""
    hit = _get("cache_hit")
    miss = _get("cache_miss")
    lookups = hit + miss

    req_total = _get("req_total")
    req_ms_total = _get("req_ms_total")

    buckets = {key: _get(f"lat_{key}") for key in [f"le{b}" for b in LATENCY_BUCKETS] + [OVERFLOW_BUCKET]}

    # Redis 探活
    redis_ok = True
    try:
        cache.set("wms:metrics:ping", "1", timeout=10)
        redis_ok = cache.get("wms:metrics:ping") == "1"
    except Exception:  # noqa: BLE001
        redis_ok = False

    return {
        "redis_ok": redis_ok,
        "cache": {
            "hit": hit,
            "miss": miss,
            "lookups": lookups,
            "hit_rate": round(hit / lookups * 100, 1) if lookups else 0.0,
        },
        "stock": {
            "change": _get("stock_change"),
            "reject": _get("stock_reject"),
            "lock_wait": _get("lock_wait"),
        },
        "request": {
            "total": req_total,
            "avg_ms": round(req_ms_total / req_total, 1) if req_total else 0.0,
            "p50_ms": _percentile_from_buckets(buckets, req_total, 0.50),
            "p95_ms": _percentile_from_buckets(buckets, req_total, 0.95),
            "err_4xx": _get("req_4xx"),
            "err_5xx": _get("req_5xx"),
        },
        "buckets": buckets,
        "bucket_bounds": LATENCY_BUCKETS,
    }


def reset():
    """清空全部指标（演示前重置用）。"""
    keys = [
        "cache_hit", "cache_miss", "stock_change", "stock_reject", "lock_wait",
        "req_total", "req_ms_total", "req_4xx", "req_5xx",
    ] + [f"lat_le{b}" for b in LATENCY_BUCKETS] + [f"lat_{OVERFLOW_BUCKET}"]
    for key in keys:
        try:
            cache.delete(f"{_KEY_PREFIX}{key}")
        except Exception:  # noqa: BLE001
            pass
