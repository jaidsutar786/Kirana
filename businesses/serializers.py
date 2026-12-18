from decimal import Decimal, InvalidOperation
from django.db import IntegrityError, transaction
from rest_framework import serializers

from accounts.phone import normalize_indian_mobile
from branches.models import BusinessBranch

from .models import (
    Business,
    BusinessType,
    Customer,
    KhataEntry,
    KhataEntryItem,
    Payment,
    phone_validator,
)


class BusinessTypeSerializer(serializers.ModelSerializer):
    class Meta:
        model = BusinessType
        fields = ["id", "name", "slug", "description"]
        read_only_fields = fields


class BusinessSerializer(serializers.ModelSerializer):
    business_type_id = serializers.PrimaryKeyRelatedField(
        source="business_type",
        queryset=BusinessType.objects.filter(is_active=True),
        write_only=True,
    )
    business_type = BusinessTypeSerializer(read_only=True)
    owner_id = serializers.UUIDField(source="owner.id", read_only=True)

    class Meta:
        model = Business
        fields = [
            "id",
            "business_name",
            "business_type",
            "business_type_id",
            "owner_id",
            "business_code",
            "contact_number",
            "email",
            "address",
            "is_active",
            "created_at",
            "updated_at",
        ]
        read_only_fields = ["id", "owner_id", "is_active", "created_at", "updated_at"]

    def validate_business_name(self, value):
        value = value.strip()
        if not value:
            raise serializers.ValidationError("Business name is required.")
        return value

    def validate_business_code(self, value):
        value = value.strip().upper()
        queryset = Business.objects.filter(business_code__iexact=value)
        if self.instance:
            queryset = queryset.exclude(pk=self.instance.pk)
        if queryset.exists():
            raise serializers.ValidationError("This business code is already in use.")
        return value

    def validate_contact_number(self, value):
        value = value.strip()
        phone_validator(value)
        return value

    def validate_email(self, value):
        return value.strip().lower()

    def validate_address(self, value):
        value = value.strip()
        if not value:
            raise serializers.ValidationError("Address is required.")
        return value

    def create(self, validated_data):
        owner = self.context["request"].user
        try:
            with transaction.atomic():
                return Business.objects.create(owner=owner, **validated_data)
        except IntegrityError as exc:
            if Business.objects.filter(
                business_code__iexact=validated_data["business_code"]
            ).exists():
                raise serializers.ValidationError(
                    {"business_code": "This business code is already in use."}
                ) from exc
            raise


class BusinessBranchSerializer(serializers.ModelSerializer):
    class Meta:
        model = BusinessBranch
        fields = [
            "id",
            "branch_name",
            "branch_code",
            "address",
            "contact_number",
            "is_active",
        ]
        read_only_fields = fields


class CustomerSerializer(serializers.ModelSerializer):
    mobile_number = serializers.CharField(
        required=False,
        allow_blank=True,
        max_length=30,
    )
    business_id = serializers.UUIDField(source="business.id", read_only=True)
    business_name = serializers.CharField(source="business.business_name", read_only=True)
    created_by_id = serializers.UUIDField(source="created_by.id", read_only=True)
    updated_by_id = serializers.UUIDField(source="updated_by.id", read_only=True)
    confirm_duplicate = serializers.BooleanField(write_only=True, required=False)

    class Meta:
        model = Customer
        fields = [
            "id",
            "business_id",
            "business_name",
            "name",
            "mobile_number",
            "village",
            "city",
            "address",
            "notes",
            "is_active",
            "archived_at",
            "created_by_id",
            "updated_by_id",
            "created_at",
            "updated_at",
            "confirm_duplicate",
        ]
        read_only_fields = [
            "id",
            "business_id",
            "business_name",
            "is_active",
            "archived_at",
            "created_by_id",
            "updated_by_id",
            "created_at",
            "updated_at",
        ]

    def validate_name(self, value):
        value = value.strip()
        if not value:
            raise serializers.ValidationError("Customer name is required.")
        return value

    def validate_mobile_number(self, value):
        value = value.strip()
        if not value:
            return ""
        return normalize_indian_mobile(value)


class KhataEntryItemSerializer(serializers.ModelSerializer):
    class Meta:
        model = KhataEntryItem
        fields = [
            "id",
            "item_name",
            "quantity",
            "unit",
            "unit_price",
            "line_total",
            "created_at",
        ]
        read_only_fields = ["id", "line_total", "created_at"]

    def validate_item_name(self, value):
        value = value.strip()
        if not value:
            raise serializers.ValidationError("Item name is required.")
        return value


class KhataEntrySerializer(serializers.ModelSerializer):
    customer_id = serializers.PrimaryKeyRelatedField(
        source="customer",
        queryset=Customer.objects.all(),
        write_only=True,
    )
    customer_name = serializers.CharField(source="customer.name", read_only=True)
    items = KhataEntryItemSerializer(many=True, required=False)
    total_amount = serializers.DecimalField(
        max_digits=12,
        decimal_places=2,
        required=False,
        allow_null=False,
        min_value=Decimal("0.01"),
    )
    created_by_name = serializers.SerializerMethodField()
    reversed_by_name = serializers.SerializerMethodField()

    class Meta:
        model = KhataEntry
        fields = [
            "id",
            "customer_id",
            "customer_name",
            "entry_date",
            "entry_mode",
            "total_amount",
            "description",
            "status",
            "items",
            "created_by_name",
            "created_by",
            "created_at",
            "updated_at",
            "reversed_by",
            "reversed_by_name",
            "reversed_at",
            "reversal_reason",
        ]
        read_only_fields = [
            "id",
            "customer_name",
            "status",
            "created_by",
            "created_by_name",
            "created_at",
            "updated_at",
            "reversed_by",
            "reversed_by_name",
            "reversed_at",
            "reversal_reason",
        ]

    def get_created_by_name(self, entry):
        user = entry.created_by
        full_name = f"{user.first_name} {user.last_name}".strip()
        return full_name or user.email or user.phone_number or str(user.pk)

    def get_reversed_by_name(self, entry):
        if not entry.reversed_by:
            return None
        user = entry.reversed_by
        full_name = f"{user.first_name} {user.last_name}".strip()
        return full_name or user.email or user.phone_number or str(user.pk)

    def validate(self, attrs):
        business = self.context["business"]
        customer = attrs.get("customer")
        if not customer:
            raise serializers.ValidationError({"customer_id": "Customer is required."})
        if customer.business_id != business.pk:
            raise serializers.ValidationError(
                {"customer_id": "Customer belongs to another business."}
            )
        if not customer.is_active:
            raise serializers.ValidationError(
                {"customer_id": "Archived customers cannot receive new Khata entries."}
            )

        mode = attrs.get("entry_mode", KhataEntry.EntryMode.QUICK_AMOUNT)
        items = attrs.get("items", [])
        if mode == KhataEntry.EntryMode.QUICK_AMOUNT:
            amount = attrs.get("total_amount")
            if amount is None:
                raise serializers.ValidationError(
                    {"total_amount": "Enter a positive purchase amount."}
                )
            attrs["total_amount"] = amount.quantize(Decimal("0.01"))
            attrs["items"] = []
        elif mode == KhataEntry.EntryMode.ITEM_WISE:
            if not items:
                raise serializers.ValidationError(
                    {"items": "At least one purchased item is required."}
                )
            total = Decimal("0.00")
            for index, item in enumerate(items):
                try:
                    quantity = Decimal(str(item["quantity"]))
                    unit_price = Decimal(str(item["unit_price"]))
                except (InvalidOperation, KeyError, TypeError):
                    raise serializers.ValidationError(
                        {"items": f"Item {index + 1} has invalid quantity or price."}
                    )
                if quantity <= 0:
                    raise serializers.ValidationError(
                        {"items": f"Item {index + 1} quantity must be positive."}
                    )
                if unit_price <= 0:
                    raise serializers.ValidationError(
                        {"items": f"Item {index + 1} unit price must be positive."}
                    )
                line_total = (quantity * unit_price).quantize(Decimal("0.01"))
                item["line_total"] = line_total
                total += line_total
            attrs["total_amount"] = total.quantize(Decimal("0.01"))
        else:
            raise serializers.ValidationError(
                {"entry_mode": "Use QUICK_AMOUNT or ITEM_WISE."}
            )
        if attrs["total_amount"] <= 0:
            raise serializers.ValidationError(
                {"total_amount": "Amount must be greater than zero."}
            )
        return attrs

    def create(self, validated_data):
        items = validated_data.pop("items", [])
        entry = KhataEntry.objects.create(
            business=self.context["business"],
            created_by=self.context["request"].user,
            **validated_data,
        )
        for item in items:
            KhataEntryItem.objects.create(entry=entry, **item)
        return entry


class PaymentSerializer(serializers.ModelSerializer):
    customer_id = serializers.PrimaryKeyRelatedField(
        source="customer",
        queryset=Customer.objects.all(),
    )
    customer_name = serializers.CharField(source="customer.name", read_only=True)
    received_by_name = serializers.SerializerMethodField()
    reversed_by_name = serializers.SerializerMethodField()
    amount = serializers.DecimalField(
        max_digits=12,
        decimal_places=2,
        min_value=Decimal("0.01"),
    )

    class Meta:
        model = Payment
        fields = [
            "id",
            "customer_id",
            "customer_name",
            "receipt_number",
            "payment_date",
            "amount",
            "payment_method",
            "reference_number",
            "notes",
            "status",
            "received_by",
            "received_by_name",
            "created_at",
            "updated_at",
            "reversed_by",
            "reversed_by_name",
            "reversed_at",
            "reversal_reason",
        ]
        read_only_fields = [
            "id",
            "customer_name",
            "receipt_number",
            "status",
            "received_by",
            "received_by_name",
            "created_at",
            "updated_at",
            "reversed_by",
            "reversed_by_name",
            "reversed_at",
            "reversal_reason",
        ]

    def get_received_by_name(self, payment):
        return self._get_user_name(payment.received_by)

    def get_reversed_by_name(self, payment):
        return self._get_user_name(payment.reversed_by) if payment.reversed_by else None

    @staticmethod
    def _get_user_name(user):
        full_name = f"{user.first_name} {user.last_name}".strip()
        return full_name or user.email or user.phone_number or str(user.pk)

    def validate(self, attrs):
        business = self.context["business"]
        customer = attrs.get("customer")
        if not customer:
            raise serializers.ValidationError({"customer_id": "Customer is required."})
        if customer.business_id != business.pk:
            raise serializers.ValidationError(
                {"customer_id": "Customer belongs to another business."}
            )
        if not customer.is_active:
            raise serializers.ValidationError(
                {"customer_id": "Archived customers cannot receive new payments."}
            )
        attrs["amount"] = attrs["amount"].quantize(Decimal("0.01"))
        return attrs
