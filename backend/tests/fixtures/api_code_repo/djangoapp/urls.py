from django.urls import include, path
from rest_framework.routers import DefaultRouter

from payments.views import PaymentViewSet, health

router = DefaultRouter()
router.register(r"payments", PaymentViewSet)

urlpatterns = [
    path("api/", include(router.urls)),
    path("health/", health),
]
