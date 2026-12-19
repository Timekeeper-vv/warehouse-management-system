"""
URL configuration for config project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/5.2/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""

from django.conf import settings
from django.conf.urls.i18n import i18n_patterns
from django.contrib import admin
from django.http import FileResponse, JsonResponse
from django.urls import include, path
from django.utils.translation import gettext_lazy as _

APP_NAME = settings.APP_NAME

admin.site.site_title = _("%(app_name)s site admin") % {"app_name": APP_NAME}
admin.site.site_header = _("%(app_name)s administration") % {"app_name": APP_NAME}
admin.site.index_title = _("Site administration")
admin.site.enable_nav_sidebar = True
admin.site.empty_value_display = "-"


def _favicon(request):
    """直接 serve 根路径的 favicon.ico（浏览器自动请求 /favicon.ico）。"""
    from pathlib import Path

    p = Path(settings.STATIC_ROOT) / "favicon.ico"
    return FileResponse(p.open("rb"), content_type="image/x-icon")


def _apple_touch_icon_placeholder(request):
    """返回空 SVG 占位响应，消除 Safari apple-touch-icon 的 404 日志。"""
    from django.http import HttpResponse

    return HttpResponse(
        '<svg xmlns="http://www.w3.org/2000/svg" width="1" height="1"/>',
        content_type="image/svg+xml",
        status=204,
    )


urlpatterns = [
    path("", include("wms.urls")),
    path(
        "healthcheck/",
        lambda request: JsonResponse({"status": "ok"}),
        name="healthcheck",
    ),
    # 根路径图标（浏览器/Safari 自动探测，不处理会一直刷 404 日志）
    path("favicon.ico", _favicon, name="favicon"),
    path("apple-touch-icon.png", _apple_touch_icon_placeholder),
    path("apple-touch-icon-precomposed.png", _apple_touch_icon_placeholder),
]

urlpatterns += i18n_patterns(
    path("admin/", admin.site.urls),
)


# DRF OpenAPI / Swagger UI（settings 已配 DEFAULT_SCHEMA_CLASS）
try:
    from drf_spectacular.views import (
        SpectacularAPIView,
        SpectacularSwaggerView,
        SpectacularRedocView,
    )
    from rest_framework.permissions import AllowAny

    _public = {"permission_classes": [AllowAny]}
    urlpatterns += [
        path("api/schema/", SpectacularAPIView.as_view(**_public), name="schema"),
        path(
            "api/docs/",
            SpectacularSwaggerView.as_view(url_name="schema", **_public),
            name="swagger-ui",
        ),
        path(
            "api/redoc/",
            SpectacularRedocView.as_view(url_name="schema", **_public),
            name="redoc",
        ),
    ]
except ImportError:
    pass  # drf_spectacular 未装时静默跳过


# Keyed on INSTALLED_APPS (dev.py adds the app), not on ENVIRONMENT: importing the
# toolbar registers its models, which fails unless the app is installed.
if "debug_toolbar" in settings.INSTALLED_APPS:
    from debug_toolbar.toolbar import debug_toolbar_urls

    urlpatterns += debug_toolbar_urls()

if "rosetta" in settings.INSTALLED_APPS:
    urlpatterns += [path("rosetta/", include("rosetta.urls"))]
