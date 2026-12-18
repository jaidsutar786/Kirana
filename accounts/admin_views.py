from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import generics, status
from rest_framework.pagination import PageNumberPagination
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from .admin_serializers import (
    AccountActionSerializer,
    ApplicationSerializer,
    ApprovedShopkeeperSerializer,
    RejectApplicationSerializer,
)
from .models import ShopkeeperAccountAction, ShopkeeperApplication, User
from .permissions import IsSuperAdmin
from .token_utils import blacklist_all_refresh_tokens


class AdminPageNumberPagination(PageNumberPagination):
    page_size = 10
    page_size_query_param = "page_size"
    max_page_size = 50


class SuperAdminAPIView(APIView):
    permission_classes = [IsAuthenticated, IsSuperAdmin]


class AdminDashboardView(SuperAdminAPIView):
    def get(self, request):
        shopkeepers = User.objects.filter(is_superuser=False)
        applications = ShopkeeperApplication.objects.all()
        recent_applications = applications.select_related("user", "reviewed_by")[:5]
        return Response(
            {
                "total_shopkeepers": shopkeepers.count(),
                "pending_applications": applications.filter(
                    status=ShopkeeperApplication.Status.PENDING
                ).count(),
                "approved_shopkeepers": shopkeepers.filter(
                    account_status=User.AccountStatus.APPROVED
                ).count(),
                "rejected_applications": applications.filter(
                    status=ShopkeeperApplication.Status.REJECTED
                ).count(),
                "suspended_shopkeepers": shopkeepers.filter(
                    account_status=User.AccountStatus.SUSPENDED
                ).count(),
                "recent_applications": ApplicationSerializer(
                    recent_applications, many=True
                ).data,
            }
        )


class ApplicationListView(generics.ListAPIView):
    permission_classes = [IsAuthenticated, IsSuperAdmin]
    serializer_class = ApplicationSerializer
    pagination_class = AdminPageNumberPagination
    application_status = None

    def get_queryset(self):
        queryset = ShopkeeperApplication.objects.filter(
            status=self.application_status
        ).select_related("user", "reviewed_by")
        query = self.request.query_params.get("search", "").strip()
        if query:
            queryset = queryset.filter(
                Q(user__phone_number__icontains=query)
                | Q(user__first_name__icontains=query)
                | Q(user__last_name__icontains=query)
            )
        return queryset.order_by("-submitted_at")


class PendingApplicationListView(ApplicationListView):
    application_status = ShopkeeperApplication.Status.PENDING


class RejectedApplicationListView(ApplicationListView):
    application_status = ShopkeeperApplication.Status.REJECTED


class ApplicationDetailView(generics.RetrieveAPIView):
    permission_classes = [IsAuthenticated, IsSuperAdmin]
    serializer_class = ApplicationSerializer
    queryset = ShopkeeperApplication.objects.select_related("user", "reviewed_by")
    lookup_url_kwarg = "application_id"


class ApproveApplicationView(SuperAdminAPIView):
    def post(self, request, application_id):
        with transaction.atomic():
            application = get_object_or_404(
                ShopkeeperApplication.objects.select_for_update().select_related("user"),
                pk=application_id,
            )
            if application.status != ShopkeeperApplication.Status.PENDING:
                return Response(
                    {"detail": "Only pending applications can be approved."},
                    status=status.HTTP_409_CONFLICT,
                )
            user = User.objects.select_for_update().get(pk=application.user_id)
            application.status = ShopkeeperApplication.Status.APPROVED
            application.reviewed_by = request.user
            application.reviewed_at = timezone.now()
            application.save(
                update_fields=["status", "reviewed_by", "reviewed_at", "updated_at"]
            )
            user.account_status = User.AccountStatus.APPROVED
            user.is_active = True
            user.save(update_fields=["account_status", "is_active", "updated_at"])
        return Response(
            {
                "detail": "Shopkeeper approved successfully.",
                "application": ApplicationSerializer(application).data,
            }
        )


class RejectApplicationView(SuperAdminAPIView):
    def post(self, request, application_id):
        serializer = RejectApplicationSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        with transaction.atomic():
            application = get_object_or_404(
                ShopkeeperApplication.objects.select_for_update().select_related("user"),
                pk=application_id,
            )
            if application.status != ShopkeeperApplication.Status.PENDING:
                return Response(
                    {"detail": "Only pending applications can be rejected."},
                    status=status.HTTP_409_CONFLICT,
                )
            user = User.objects.select_for_update().get(pk=application.user_id)
            application.status = ShopkeeperApplication.Status.REJECTED
            application.reviewed_by = request.user
            application.reviewed_at = timezone.now()
            application.rejection_reason = serializer.validated_data["reason"]
            application.admin_remarks = serializer.validated_data.get(
                "admin_remarks", ""
            )
            application.save(
                update_fields=[
                    "status",
                    "reviewed_by",
                    "reviewed_at",
                    "rejection_reason",
                    "admin_remarks",
                    "updated_at",
                ]
            )
            user.account_status = User.AccountStatus.REJECTED
            user.is_active = True
            user.save(update_fields=["account_status", "is_active", "updated_at"])
        return Response(
            {
                "detail": "Shopkeeper application rejected.",
                "application": ApplicationSerializer(application).data,
            }
        )


class ShopkeeperListView(generics.ListAPIView):
    permission_classes = [IsAuthenticated, IsSuperAdmin]
    serializer_class = ApprovedShopkeeperSerializer
    pagination_class = AdminPageNumberPagination
    account_status = User.AccountStatus.APPROVED

    def get_queryset(self):
        queryset = User.objects.filter(
            is_superuser=False,
            account_status=self.account_status,
        )
        query = self.request.query_params.get("search", "").strip()
        if query:
            queryset = queryset.filter(
                Q(phone_number__icontains=query)
                | Q(first_name__icontains=query)
                | Q(last_name__icontains=query)
            )
        return queryset.order_by("-created_at")


class ApprovedShopkeeperListView(ShopkeeperListView):
    account_status = User.AccountStatus.APPROVED


class SuspendedShopkeeperListView(ShopkeeperListView):
    account_status = User.AccountStatus.SUSPENDED


class ShopkeeperAccountActionView(SuperAdminAPIView):
    action = None
    required_status = None
    new_status = None
    is_active_value = None
    success_message = ""

    def post(self, request, user_id):
        serializer = AccountActionSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        with transaction.atomic():
            user = get_object_or_404(
                User.objects.select_for_update(),
                pk=user_id,
                is_superuser=False,
            )
            if user.account_status != self.required_status:
                return Response(
                    {
                        "detail": (
                            f"Only {self.required_status.lower()} shopkeepers can be "
                            f"{self.action.lower()}."
                        )
                    },
                    status=status.HTTP_409_CONFLICT,
                )
            user.account_status = self.new_status
            user.is_active = self.is_active_value
            user.auth_token_version += 1
            user.save(
                update_fields=[
                    "account_status",
                    "is_active",
                    "auth_token_version",
                    "updated_at",
                ]
            )
            blacklist_all_refresh_tokens(user)
            ShopkeeperAccountAction.objects.create(
                user=user,
                actor=request.user,
                action=self.action,
                reason=serializer.validated_data.get("reason", ""),
            )
        return Response({"detail": self.success_message})


class SuspendShopkeeperView(ShopkeeperAccountActionView):
    action = ShopkeeperAccountAction.Action.SUSPENDED
    required_status = User.AccountStatus.APPROVED
    new_status = User.AccountStatus.SUSPENDED
    is_active_value = False
    success_message = "Shopkeeper account suspended."


class ReactivateShopkeeperView(ShopkeeperAccountActionView):
    action = ShopkeeperAccountAction.Action.REACTIVATED
    required_status = User.AccountStatus.SUSPENDED
    new_status = User.AccountStatus.APPROVED
    is_active_value = True
    success_message = "Shopkeeper account reactivated."
