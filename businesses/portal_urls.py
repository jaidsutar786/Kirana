from django.urls import path

from .portal_views import (
    CustomerPortalInvitationPINResetView,
    CustomerPortalInvitationSetupView,
    PortalLogoutView,
    PortalMeView,
    PortalPINLoginView,
    PortalPINSetupView,
    PortalPaymentsView,
    PortalProfileView,
    PortalPurchasesView,
    PortalRefreshView,
    PortalShopDetailView,
    PortalShopLedgerView,
    PortalShopsView,
    PortalTransactionDetailView,
)

urlpatterns = [
    path("auth/login/", PortalPINLoginView.as_view(), name="portal-pin-login"),
    path("auth/set-pin/", PortalPINSetupView.as_view(), name="portal-set-pin"),
    path("auth/refresh/", PortalRefreshView.as_view(), name="portal-refresh"),
    path("auth/logout/", PortalLogoutView.as_view(), name="portal-logout"),
    path("auth/me/", PortalMeView.as_view(), name="portal-me"),
    path("shops/", PortalShopsView.as_view(), name="portal-shops"),
    path("shops/<uuid:shop_link_id>/", PortalShopDetailView.as_view(), name="portal-shop-detail"),
    path(
        "shops/<uuid:shop_link_id>/summary/",
        PortalShopDetailView.as_view(),
        name="portal-shop-summary",
    ),
    path(
        "shops/<uuid:shop_link_id>/ledger/",
        PortalShopLedgerView.as_view(),
        name="portal-shop-ledger",
    ),
    path(
        "shops/<uuid:shop_link_id>/purchases/",
        PortalPurchasesView.as_view(),
        name="portal-shop-purchases",
    ),
    path(
        "shops/<uuid:shop_link_id>/payments/",
        PortalPaymentsView.as_view(),
        name="portal-shop-payments",
    ),
    path(
        "shops/<uuid:shop_link_id>/ledger/<uuid:transaction_id>/",
        PortalTransactionDetailView.as_view(),
        name="portal-transaction-detail",
    ),
    path("profile/", PortalProfileView.as_view(), name="portal-profile"),
    path(
        "invitations/<str:token>/setup/",
        CustomerPortalInvitationSetupView.as_view(),
        name="portal-invitation-setup",
    ),
    path(
        "invitations/<str:token>/reset-pin/",
        CustomerPortalInvitationPINResetView.as_view(),
        name="portal-invitation-reset-pin",
    ),
]
