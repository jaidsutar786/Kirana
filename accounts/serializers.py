from django.contrib.auth import password_validation
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import IntegrityError, transaction
from rest_framework import serializers
from rest_framework.exceptions import AuthenticationFailed, PermissionDenied

from businesses.models import BusinessMembership

from .models import ShopkeeperApplication, User
from .phone import normalize_indian_mobile


class MembershipBusinessSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    business_name = serializers.CharField()
    business_code = serializers.CharField()
    business_type = serializers.CharField(source="business_type.name")


class BusinessMembershipProfileSerializer(serializers.ModelSerializer):
    business = MembershipBusinessSerializer(read_only=True)

    class Meta:
        model = BusinessMembership
        fields = ["id", "business", "role", "joined_at"]


class UserProfileSerializer(serializers.ModelSerializer):
    memberships = serializers.SerializerMethodField()
    role = serializers.SerializerMethodField()

    class Meta:
        model = User
        fields = [
            "id",
            "email",
            "phone_number",
            "first_name",
            "last_name",
            "is_active",
            "account_status",
            "role",
            "created_at",
            "memberships",
        ]
        read_only_fields = fields

    def get_role(self, user):
        return "SUPER_ADMIN" if user.is_superuser else "SHOPKEEPER"

    def get_memberships(self, user):
        memberships = (
            user.business_memberships.filter(
                is_active=True,
                business__is_active=True,
            )
            .select_related("business", "business__business_type")
            .order_by("business__business_name")
        )
        return BusinessMembershipProfileSerializer(memberships, many=True).data


class RegistrationSerializer(serializers.Serializer):
    owner_name = serializers.CharField(max_length=150, trim_whitespace=True)
    mobile_number = serializers.CharField(max_length=30)
    password = serializers.CharField(write_only=True, trim_whitespace=False)
    confirm_password = serializers.CharField(write_only=True, trim_whitespace=False)

    def validate_owner_name(self, value):
        value = value.strip()
        if not value:
            raise serializers.ValidationError("Owner name is required.")
        return value

    def validate_mobile_number(self, value):
        mobile = normalize_indian_mobile(value)
        if User.objects.filter(phone_number=mobile).exists():
            raise serializers.ValidationError(
                "An account with this mobile number already exists."
            )
        return mobile

    def validate(self, attrs):
        if attrs["password"] != attrs["confirm_password"]:
            raise serializers.ValidationError(
                {"confirm_password": "The passwords do not match."}
            )
        candidate = User(
            phone_number=attrs["mobile_number"],
            first_name=attrs["owner_name"],
        )
        try:
            password_validation.validate_password(attrs["password"], user=candidate)
        except DjangoValidationError as exc:
            raise serializers.ValidationError({"password": list(exc.messages)}) from exc
        return attrs

    def create(self, validated_data):
        validated_data.pop("confirm_password")
        password = validated_data.pop("password")
        mobile_number = validated_data.pop("mobile_number")
        owner_name = validated_data.pop("owner_name")
        try:
            with transaction.atomic():
                user = User.objects.create_user(
                    email=None,
                    phone_number=mobile_number,
                    first_name=owner_name,
                    account_status=User.AccountStatus.PENDING,
                    is_active=True,
                    password=password,
                )
                ShopkeeperApplication.objects.create(user=user)
                return user
        except IntegrityError as exc:
            if User.objects.filter(phone_number=mobile_number).exists():
                raise serializers.ValidationError(
                    {"mobile_number": "An account with this mobile number already exists."}
                ) from exc
            raise


class EmailLoginSerializer(serializers.Serializer):
    identifier = serializers.CharField(max_length=254)
    password = serializers.CharField(write_only=True, trim_whitespace=False)

    default_error_messages = {
        "invalid_credentials": "Invalid email/mobile number or password.",
    }

    def validate(self, attrs):
        identifier = attrs["identifier"].strip()
        user = None
        if "@" in identifier:
            user = User.objects.filter(email__iexact=identifier).first()
        else:
            try:
                mobile = normalize_indian_mobile(identifier)
            except serializers.ValidationError:
                mobile = None
            if mobile:
                user = User.objects.filter(phone_number=mobile).first()

        if not user or not user.check_password(attrs["password"]):
            raise serializers.ValidationError(
                {"detail": self.error_messages["invalid_credentials"]},
                code="authorization",
            )
        if user.is_superuser:
            if not user.is_active:
                raise serializers.ValidationError(
                    {"detail": self.error_messages["invalid_credentials"]},
                    code="authorization",
                )
        elif user.account_status == User.AccountStatus.PENDING:
            raise PermissionDenied(
                "Your registration is waiting for Super Admin approval."
            )
        elif user.account_status == User.AccountStatus.REJECTED:
            raise PermissionDenied(
                "Your registration was rejected. Please contact the administrator."
            )
        elif user.account_status == User.AccountStatus.SUSPENDED:
            raise PermissionDenied(
                "Your account is suspended. Please contact the administrator."
            )
        elif not user.is_active or user.account_status != User.AccountStatus.APPROVED:
            raise AuthenticationFailed("Invalid email/mobile number or password.")
        attrs["user"] = user
        return attrs


class PasswordChangeSerializer(serializers.Serializer):
    current_password = serializers.CharField(write_only=True, trim_whitespace=False)
    new_password = serializers.CharField(write_only=True, trim_whitespace=False)
    confirm_password = serializers.CharField(write_only=True, trim_whitespace=False)

    def validate(self, attrs):
        user = self.context["request"].user
        if not user.check_password(attrs["current_password"]):
            raise serializers.ValidationError(
                {"current_password": "Current password is incorrect."}
            )
        if attrs["new_password"] != attrs["confirm_password"]:
            raise serializers.ValidationError(
                {"confirm_password": "The passwords do not match."}
            )
        try:
            password_validation.validate_password(attrs["new_password"], user=user)
        except DjangoValidationError as exc:
            raise serializers.ValidationError({"new_password": list(exc.messages)}) from exc
        return attrs


class ForgotPasswordSerializer(serializers.Serializer):
    email = serializers.EmailField()

    def validate_email(self, value):
        return value.strip().lower()


class PasswordResetSerializer(serializers.Serializer):
    uid = serializers.CharField()
    token = serializers.CharField()
    new_password = serializers.CharField(write_only=True, trim_whitespace=False)
    confirm_password = serializers.CharField(write_only=True, trim_whitespace=False)

    def validate(self, attrs):
        if attrs["new_password"] != attrs["confirm_password"]:
            raise serializers.ValidationError(
                {"confirm_password": "The passwords do not match."}
            )
        return attrs
