"""Auth URL patterns."""
from django.urls import path

from apps.users.views import (
    AcceptInvitationApiView,
    CurrentUserView,
    InvitationAcceptView,
    LoginView,
    LogoutView,
    PasswordChangeView,
    TokenRefreshView,
)

urlpatterns = [
    # JSON endpoint consumed by the frontend /accept-invitation page.
    path("accept-invitation/", AcceptInvitationApiView.as_view(), name="auth-accept-invitation-api"),
    path(
        "accept-invitation/<str:uidb64>/<str:token>/",
        InvitationAcceptView.as_view(),
        name="auth-accept-invitation",
    ),
    path("login/", LoginView.as_view(), name="auth-login"),
    path("refresh/", TokenRefreshView.as_view(), name="auth-refresh"),
    path("logout/", LogoutView.as_view(), name="auth-logout"),
    path("password/change/", PasswordChangeView.as_view(), name="auth-password-change"),
    path("me/", CurrentUserView.as_view(), name="auth-me"),
]
