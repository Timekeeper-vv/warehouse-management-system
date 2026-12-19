"""请求耗时采集中间件。

放在中间件链靠前的位置，可覆盖绝大多数业务请求的端到端耗时。
静态资源与监控页面自身的轮询请求会被跳过，避免指标被噪声污染。
"""

import time

from . import metrics

# 这些前缀的请求不计入业务指标
SKIP_PREFIXES = (
    "/static/",
    "/media/",
    "/favicon.ico",
    "/apple-touch-icon",
    "/ops/",
)


class MetricsMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        path = request.path
        if path.startswith(SKIP_PREFIXES):
            return self.get_response(request)

        started = time.perf_counter()
        response = self.get_response(request)
        elapsed_ms = (time.perf_counter() - started) * 1000
        metrics.record_request(path, response.status_code, elapsed_ms)
        return response
