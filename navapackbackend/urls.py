from django.contrib import admin
from django.urls import include, path
from django.conf import settings
from django.conf.urls.static import static
from django.http import JsonResponse
from django.urls import reverse


def index(request):
    return JsonResponse({
        "name": "Navapack Backend",
        "links": {
            "admin": reverse("admin:index"),
            "products": reverse("product-list-create"),
        },
    })

urlpatterns = [
    path("", index, name="index"),
    path("admin/", admin.site.urls),
    path("api/erp/", include("accounts.erp_urls")),
    path("api/", include("products.urls")),
    path("api/", include("Auth.urls")),
    path("api/", include("marketing.urls")),
]+ static(settings.STATIC_URL, document_root=settings.STATIC_ROOT)
