from rest_framework.permissions import BasePermission

from .models import User


class IsSuperAdmin(BasePermission):
    message = "Super Admin access is required."

    def has_permission(self, request, view):
        user = request.user
        return bool(
            user
            and user.is_authenticated
            and user.is_active
            and user.is_staff
            and user.is_superuser
            and user.account_status == User.AccountStatus.APPROVED
        )


class IsApprovedShopkeeper(BasePermission):
    message = "An approved shopkeeper account is required."

    def has_permission(self, request, view):
        user = request.user
        return bool(
            user
            and user.is_authenticated
            and user.is_active
            and not user.is_superuser
            and user.account_status == User.AccountStatus.APPROVED
        )


class IsApprovedAccount(BasePermission):
    message = "An active, approved account is required."

    def has_permission(self, request, view):
        user = request.user
        if not user or not user.is_authenticated or not user.is_active:
            return False
        return user.account_status == User.AccountStatus.APPROVED
