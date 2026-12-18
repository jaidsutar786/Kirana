from django.urls import path

from .admin_views import (
    AdminDashboardView,
    ApproveApplicationView,
    ApprovedShopkeeperListView,
    ApplicationDetailView,
    PendingApplicationListView,
    ReactivateShopkeeperView,
    RejectApplicationView,
    RejectedApplicationListView,
    SuspendShopkeeperView,
    SuspendedShopkeeperListView,
)

urlpatterns = [
    path("dashboard/", AdminDashboardView.as_view(), name="admin-dashboard"),
    path(
        "applications/pending/",
        PendingApplicationListView.as_view(),
        name="admin-applications-pending",
    ),
    path(
        "applications/rejected/",
        RejectedApplicationListView.as_view(),
        name="admin-applications-rejected",
    ),
    path(
        "applications/<uuid:application_id>/",
        ApplicationDetailView.as_view(),
        name="admin-application-detail",
    ),
    path(
        "applications/<uuid:application_id>/approve/",
        ApproveApplicationView.as_view(),
        name="admin-application-approve",
    ),
    path(
        "applications/<uuid:application_id>/reject/",
        RejectApplicationView.as_view(),
        name="admin-application-reject",
    ),
    path(
        "shopkeepers/approved/",
        ApprovedShopkeeperListView.as_view(),
        name="admin-shopkeepers-approved",
    ),
    path(
        "shopkeepers/suspended/",
        SuspendedShopkeeperListView.as_view(),
        name="admin-shopkeepers-suspended",
    ),
    path(
        "shopkeepers/<uuid:user_id>/suspend/",
        SuspendShopkeeperView.as_view(),
        name="admin-shopkeeper-suspend",
    ),
    path(
        "shopkeepers/<uuid:user_id>/reactivate/",
        ReactivateShopkeeperView.as_view(),
        name="admin-shopkeeper-reactivate",
    ),
]
