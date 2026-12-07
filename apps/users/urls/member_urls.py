"""Member management URL patterns."""
from django.urls import include, path
from rest_framework.routers import DefaultRouter

from apps.users.views import MemberViewSet, PermissionViewSet, RoleViewSet
from apps.contributions.views import MyContributionsViewSet, ShareholdingViewSet, ExitRequestViewSet

router = DefaultRouter()
# Register the fixed paths BEFORE the "" member routes: the member detail
# route (members/{pk}/) would otherwise swallow "roles" and "permissions"
# as a primary key and 404 them.
router.register(r"roles", RoleViewSet, basename="role")
router.register(r"permissions", PermissionViewSet, basename="permission")
router.register(r"", MemberViewSet, basename="member")

urlpatterns = [
    path("me/contributions/summary/", MyContributionsViewSet.as_view({"get": "summary"}), name="member-contribution-summary"),
    path("me/shareholdings/", ShareholdingViewSet.as_view({"get": "mine"}), name="member-shareholdings"),
    path("me/exit-requests/", ExitRequestViewSet.as_view({"get": "list", "post": "create"}), name="member-exit-requests"),
    path("me/exit-settlement/", ExitRequestViewSet.as_view({"get": "estimate"}), name="member-exit-estimate"),
    path("", include(router.urls)),
]
