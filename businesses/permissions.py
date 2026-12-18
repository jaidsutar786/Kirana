from rest_framework.permissions import BasePermission, SAFE_METHODS
from django.shortcuts import get_object_or_404

from .models import Business, BusinessMembership


def get_accessible_business(user, business_id):
    return get_object_or_404(
        Business.objects.filter(
            memberships__user=user,
            memberships__is_active=True,
            is_active=True,
        ).distinct(),
        pk=business_id,
    )


class IsBusinessOwnerOrAdmin(BasePermission):
    def has_object_permission(self, request, view, business):
        if request.method in SAFE_METHODS:
            return True
        if business.owner_id == request.user.id:
            return True
        return BusinessMembership.objects.filter(
            business=business,
            user=request.user,
            role=BusinessMembership.Role.ADMIN,
            is_active=True,
        ).exists()
