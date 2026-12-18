from django.contrib.auth import get_user_model
from rest_framework import serializers

from .models import ShopkeeperApplication

User = get_user_model()


class ApplicationSerializer(serializers.ModelSerializer):
    user_id = serializers.UUIDField(source="user.id", read_only=True)
    owner_name = serializers.CharField(source="user.first_name", read_only=True)
    mobile_number = serializers.CharField(source="user.phone_number", read_only=True)
    reviewed_by_name = serializers.SerializerMethodField()

    class Meta:
        model = ShopkeeperApplication
        fields = [
            "id",
            "user_id",
            "owner_name",
            "mobile_number",
            "status",
            "submitted_at",
            "reviewed_at",
            "reviewed_by_name",
            "rejection_reason",
            "admin_remarks",
        ]
        read_only_fields = fields

    def get_reviewed_by_name(self, application):
        reviewer = application.reviewed_by
        if not reviewer:
            return None
        name = f"{reviewer.first_name} {reviewer.last_name}".strip()
        return name or reviewer.email or reviewer.phone_number


class ApprovedShopkeeperSerializer(serializers.ModelSerializer):
    owner_name = serializers.CharField(source="first_name", read_only=True)
    mobile_number = serializers.CharField(source="phone_number", read_only=True)
    approved_at = serializers.SerializerMethodField()

    class Meta:
        model = User
        fields = [
            "id",
            "owner_name",
            "mobile_number",
            "account_status",
            "created_at",
            "approved_at",
        ]
        read_only_fields = fields

    def get_approved_at(self, user):
        application = user.shopkeeper_applications.filter(
            status=ShopkeeperApplication.Status.APPROVED
        ).order_by("-reviewed_at").first()
        return application.reviewed_at if application else None


class RejectApplicationSerializer(serializers.Serializer):
    reason = serializers.CharField(max_length=2000, trim_whitespace=True)
    admin_remarks = serializers.CharField(
        max_length=4000,
        required=False,
        allow_blank=True,
        trim_whitespace=True,
    )

    def validate_reason(self, value):
        if not value:
            raise serializers.ValidationError("A rejection reason is required.")
        return value


class AccountActionSerializer(serializers.Serializer):
    reason = serializers.CharField(
        max_length=2000,
        required=False,
        allow_blank=True,
        trim_whitespace=True,
    )
