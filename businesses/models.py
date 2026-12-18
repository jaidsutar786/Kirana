from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import RegexValidator
from django.conf import settings
from django.db import models, transaction
from django.utils.text import slugify

from core.models import TimeStampedModel, UUIDModel

phone_validator = RegexValidator(
    regex=r"^[0-9+().\-\s]{7,30}$",
    message="Enter a valid phone number.",
)


class BusinessType(UUIDModel):
    name = models.CharField(max_length=100, unique=True)
    slug = models.SlugField(max_length=120, unique=True)
    description = models.TextField(blank=True)
    is_active = models.BooleanField(default=True, db_index=True)

    class Meta:
        ordering = ["name"]

    def save(self, *args, **kwargs):
        self.name = self.name.strip()
        if not self.slug:
            self.slug = slugify(self.name)
        super().save(*args, **kwargs)

    def __str__(self):
        return self.name


class Business(UUIDModel, TimeStampedModel):
    business_name = models.CharField(max_length=180)
    business_type = models.ForeignKey(
        BusinessType,
        on_delete=models.PROTECT,
        related_name="businesses",
    )
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="owned_businesses",
    )
    business_code = models.CharField(max_length=40, unique=True)
    contact_number = models.CharField(max_length=30, validators=[phone_validator])
    email = models.EmailField(blank=True)
    address = models.TextField()
    is_active = models.BooleanField(default=True, db_index=True)
    payment_sequence = models.PositiveBigIntegerField(default=0, editable=False)

    class Meta:
        ordering = ["business_name"]
        indexes = [
            models.Index(fields=["owner", "is_active"], name="businesses_owner_active_idx"),
            models.Index(fields=["business_type", "is_active"], name="businesses_type_active_idx"),
        ]

    def save(self, *args, **kwargs):
        self.business_name = self.business_name.strip()
        self.business_code = self.business_code.strip().upper()
        with transaction.atomic():
            previous_owner_id = None
            if not self._state.adding:
                previous_owner_id = (
                    type(self).objects.filter(pk=self.pk)
                    .values_list("owner_id", flat=True)
                    .first()
                )

            super().save(*args, **kwargs)

            if previous_owner_id and previous_owner_id != self.owner_id:
                BusinessMembership.objects.filter(
                    business=self,
                    user_id=previous_owner_id,
                    role=BusinessMembership.Role.OWNER,
                ).update(role=BusinessMembership.Role.ADMIN)

            BusinessMembership.objects.update_or_create(
                business=self,
                user_id=self.owner_id,
                defaults={
                    "role": BusinessMembership.Role.OWNER,
                    "is_active": True,
                },
            )
            BusinessSettings.objects.get_or_create(business=self)

    def __str__(self):
        return self.business_name


class BusinessMembership(UUIDModel):
    class Role(models.TextChoices):
        OWNER = "owner", "Owner"
        ADMIN = "admin", "Admin"
        MANAGER = "manager", "Manager"
        MEMBER = "member", "Member"

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="business_memberships",
    )
    business = models.ForeignKey(
        Business,
        on_delete=models.CASCADE,
        related_name="memberships",
    )
    role = models.CharField(max_length=20, choices=Role.choices, default=Role.MEMBER)
    is_active = models.BooleanField(default=True, db_index=True)
    joined_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["joined_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["user", "business"],
                name="businesses_unique_user_membership",
            ),
            models.UniqueConstraint(
                fields=["business"],
                condition=models.Q(role="owner"),
                name="businesses_unique_owner_membership",
            ),
        ]
        indexes = [
            models.Index(fields=["user", "is_active"], name="memberships_user_active_idx"),
            models.Index(fields=["business", "is_active"], name="member_business_active_idx"),
        ]

    def clean(self):
        super().clean()
        if self.business_id and self.user_id:
            from django.core.exceptions import ValidationError

            owner_id = self.business.owner_id
            if self.role == self.Role.OWNER and owner_id != self.user_id:
                raise ValidationError({"user": "The owner membership must match the business owner."})
            if owner_id == self.user_id and (
                self.role != self.Role.OWNER or not self.is_active
            ):
                raise ValidationError(
                    {"role": "The business owner must keep an active owner membership."}
                )

    def save(self, *args, **kwargs):
        self.full_clean()
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.user} - {self.business} ({self.get_role_display()})"


class BusinessSettings(UUIDModel, TimeStampedModel):
    business = models.OneToOneField(
        Business,
        on_delete=models.CASCADE,
        related_name="settings",
    )
    currency = models.CharField(max_length=3, default="USD")
    timezone = models.CharField(max_length=64, default="UTC")
    date_format = models.CharField(max_length=32, default="YYYY-MM-DD")
    tax_configuration = models.JSONField(default=dict, blank=True)
    invoice_configuration = models.JSONField(default=dict, blank=True)

    def __str__(self):
        return f"Settings for {self.business.business_name}"


class Customer(UUIDModel, TimeStampedModel):
    business = models.ForeignKey(
        Business,
        on_delete=models.PROTECT,
        related_name="customers",
    )
    name = models.CharField(max_length=180)
    mobile_number = models.CharField(max_length=13, blank=True, default="")
    village = models.CharField(max_length=120, blank=True)
    city = models.CharField(max_length=120, blank=True)
    address = models.TextField(blank=True)
    notes = models.TextField(blank=True)
    is_active = models.BooleanField(default=True, db_index=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="created_customers",
    )
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="updated_customers",
    )
    archived_at = models.DateTimeField(blank=True, null=True)

    class Meta:
        ordering = ["-created_at", "id"]
        indexes = [
            models.Index(
                fields=["business", "is_active", "-created_at"],
                name="cust_biz_active_created_idx",
            ),
            models.Index(fields=["business", "name"], name="cust_biz_name_idx"),
            models.Index(
                fields=["business", "mobile_number"],
                name="cust_biz_mobile_idx",
            ),
        ]

    def __str__(self):
        return f"{self.name} ({self.business.business_name})"


class CustomerPortalAccount(UUIDModel, TimeStampedModel):
    mobile_number = models.CharField(max_length=13, unique=True)
    pin_hash = models.CharField(max_length=128, blank=True)
    is_active = models.BooleanField(default=True, db_index=True)
    display_name = models.CharField(max_length=120, blank=True)
    last_login = models.DateTimeField(blank=True, null=True)

    @property
    def is_authenticated(self):
        return True

    @property
    def is_anonymous(self):
        return False

    def __str__(self):
        return self.mobile_number


class CustomerPortalLink(UUIDModel, TimeStampedModel):
    class Status(models.TextChoices):
        PENDING = "PENDING", "Pending"
        ACTIVE = "ACTIVE", "Active"
        REVOKED = "REVOKED", "Revoked"

    portal_account = models.ForeignKey(
        CustomerPortalAccount,
        on_delete=models.PROTECT,
        related_name="shop_links",
        blank=True,
        null=True,
    )
    customer = models.OneToOneField(
        Customer,
        on_delete=models.PROTECT,
        related_name="portal_link",
    )
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.PENDING, db_index=True)
    linked_at = models.DateTimeField(blank=True, null=True)
    revoked_at = models.DateTimeField(blank=True, null=True)

    class Meta:
        indexes = [models.Index(fields=["portal_account", "status"], name="portal_link_acct_status_idx")]


class CustomerPortalInvitation(UUIDModel, TimeStampedModel):
    class Purpose(models.TextChoices):
        ACCESS = "ACCESS", "Portal access"
        PIN_RESET = "PIN_RESET", "PIN reset"

    class Status(models.TextChoices):
        PENDING = "PENDING", "Pending"
        ACCEPTED = "ACCEPTED", "Accepted"
        EXPIRED = "EXPIRED", "Expired"
        REVOKED = "REVOKED", "Revoked"

    customer = models.ForeignKey(Customer, on_delete=models.PROTECT, related_name="portal_invitations")
    business = models.ForeignKey(Business, on_delete=models.PROTECT, related_name="portal_invitations")
    token_hash = models.CharField(max_length=64, unique=True)
    purpose = models.CharField(max_length=12, choices=Purpose.choices, default=Purpose.ACCESS)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.PENDING, db_index=True)
    expires_at = models.DateTimeField(db_index=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="created_portal_invitations",
    )
    accepted_by = models.ForeignKey(
        CustomerPortalAccount,
        on_delete=models.PROTECT,
        related_name="accepted_invitations",
        blank=True,
        null=True,
    )
    accepted_at = models.DateTimeField(blank=True, null=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["customer"],
                condition=models.Q(status="PENDING"),
                name="portal_one_pending_invite_customer",
            ),
        ]
        indexes = [models.Index(fields=["business", "customer", "status"], name="portal_inv_biz_cust_status_idx")]


class CustomerPortalThrottleBucket(UUIDModel):
    scope = models.CharField(max_length=8)
    fingerprint = models.CharField(max_length=64)
    window_start = models.DateTimeField()
    count = models.PositiveSmallIntegerField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["scope", "fingerprint", "window_start"],
                name="portal_throttle_scope_fingerprint_window_unique",
            ),
        ]
        indexes = [models.Index(fields=["window_start"], name="portal_throttle_window_idx")]


class CustomerPortalSession(UUIDModel):
    portal_account = models.ForeignKey(
        CustomerPortalAccount,
        on_delete=models.CASCADE,
        related_name="sessions",
    )
    refresh_jti = models.UUIDField(unique=True)
    expires_at = models.DateTimeField(db_index=True)
    revoked_at = models.DateTimeField(blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)

class KhataEntry(UUIDModel, TimeStampedModel):
    class EntryMode(models.TextChoices):
        QUICK_AMOUNT = "QUICK_AMOUNT", "Quick Amount"
        ITEM_WISE = "ITEM_WISE", "Item-wise"

    class Status(models.TextChoices):
        POSTED = "POSTED", "Posted"
        REVERSED = "REVERSED", "Reversed"

    business = models.ForeignKey(
        Business,
        on_delete=models.PROTECT,
        related_name="khata_entries",
    )
    customer = models.ForeignKey(
        Customer,
        on_delete=models.PROTECT,
        related_name="khata_entries",
    )
    entry_date = models.DateField(db_index=True)
    entry_mode = models.CharField(
        max_length=20,
        choices=EntryMode.choices,
        default=EntryMode.QUICK_AMOUNT,
        db_index=True,
    )
    total_amount = models.DecimalField(max_digits=12, decimal_places=2)
    description = models.TextField(blank=True)
    status = models.CharField(
        max_length=12,
        choices=Status.choices,
        default=Status.POSTED,
        db_index=True,
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="created_khata_entries",
    )
    reversed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="reversed_khata_entries",
        blank=True,
        null=True,
    )
    reversed_at = models.DateTimeField(blank=True, null=True)
    reversal_reason = models.TextField(blank=True)

    class Meta:
        ordering = ["-entry_date", "-created_at", "-id"]
        indexes = [
            models.Index(
                fields=["business", "customer", "entry_date"],
                name="khata_biz_cust_date_idx",
            ),
            models.Index(fields=["business", "entry_date"], name="khata_biz_date_idx"),
            models.Index(fields=["business", "status"], name="khata_biz_status_idx"),
        ]

    def clean(self):
        super().clean()
        if self.business_id and self.customer_id:
            if self.customer.business_id != self.business_id:
                raise ValidationError(
                    {"customer": "Customer must belong to the selected business."}
                )
        if self.total_amount is not None and self.total_amount <= 0:
            raise ValidationError({"total_amount": "Amount must be greater than zero."})

    def save(self, *args, **kwargs):
        self.description = self.description.strip()
        if self.reversal_reason:
            self.reversal_reason = self.reversal_reason.strip()
        super().save(*args, **kwargs)


class KhataEntryItem(UUIDModel, TimeStampedModel):
    entry = models.ForeignKey(
        KhataEntry,
        on_delete=models.CASCADE,
        related_name="items",
    )
    item_name = models.CharField(max_length=180)
    quantity = models.DecimalField(max_digits=12, decimal_places=3)
    unit = models.CharField(max_length=40, blank=True)
    unit_price = models.DecimalField(max_digits=12, decimal_places=2)
    line_total = models.DecimalField(max_digits=12, decimal_places=2)


class Payment(UUIDModel, TimeStampedModel):
    class Method(models.TextChoices):
        CASH = "CASH", "Cash"
        UPI = "UPI", "UPI"
        BANK_TRANSFER = "BANK_TRANSFER", "Bank transfer"
        CARD = "CARD", "Card"
        CHEQUE = "CHEQUE", "Cheque"
        OTHER = "OTHER", "Other"

    class Status(models.TextChoices):
        POSTED = "POSTED", "Posted"
        REVERSED = "REVERSED", "Reversed"

    business = models.ForeignKey(
        Business,
        on_delete=models.PROTECT,
        related_name="payments",
    )
    customer = models.ForeignKey(
        Customer,
        on_delete=models.PROTECT,
        related_name="payments",
    )
    receipt_number = models.CharField(max_length=32)
    payment_date = models.DateField(db_index=True)
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    payment_method = models.CharField(max_length=20, choices=Method.choices)
    reference_number = models.CharField(max_length=120, blank=True)
    notes = models.TextField(blank=True)
    status = models.CharField(
        max_length=12,
        choices=Status.choices,
        default=Status.POSTED,
        db_index=True,
    )
    received_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="received_payments",
    )
    reversed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="reversed_payments",
        blank=True,
        null=True,
    )
    reversed_at = models.DateTimeField(blank=True, null=True)
    reversal_reason = models.TextField(blank=True)

    class Meta:
        ordering = ["-payment_date", "-created_at", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["business", "receipt_number"],
                name="payment_biz_receipt_unique",
            ),
            models.CheckConstraint(
                condition=models.Q(amount__gt=0),
                name="payment_amount_positive",
            ),
        ]
        indexes = [
            models.Index(
                fields=["business", "customer", "payment_date"],
                name="payment_biz_cust_date_idx",
            ),
            models.Index(fields=["business", "payment_date"], name="payment_biz_date_idx"),
            models.Index(fields=["business", "status"], name="payment_biz_status_idx"),
        ]

    def clean(self):
        super().clean()
        if self.business_id and self.customer_id:
            if self.customer.business_id != self.business_id:
                raise ValidationError(
                    {"customer": "Customer must belong to the selected business."}
                )
        if self.amount is not None and self.amount <= 0:
            raise ValidationError({"amount": "Amount must be greater than zero."})

    def save(self, *args, **kwargs):
        self.reference_number = self.reference_number.strip()
        self.notes = self.notes.strip()
        if self.reversal_reason:
            self.reversal_reason = self.reversal_reason.strip()
        if self.status == self.Status.REVERSED and not (
            self.reversed_by_id and self.reversed_at and self.reversal_reason
        ):
            raise ValidationError("A reversed payment requires a complete reversal audit.")
        if not self._state.adding:
            previous = type(self).objects.get(pk=self.pk)
            immutable_fields = (
                "business_id",
                "customer_id",
                "receipt_number",
                "payment_date",
                "amount",
                "payment_method",
                "reference_number",
                "notes",
                "received_by_id",
            )
            if any(getattr(previous, field) != getattr(self, field) for field in immutable_fields):
                raise ValidationError("Posted payments cannot be edited.")
            if previous.status == self.Status.REVERSED and self.status != self.Status.REVERSED:
                raise ValidationError("A reversed payment cannot be restored.")
            if previous.status == self.Status.REVERSED and (
                previous.reversed_by_id != self.reversed_by_id
                or previous.reversed_at != self.reversed_at
                or previous.reversal_reason != self.reversal_reason
            ):
                raise ValidationError("Payment reversal audit cannot be edited.")
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.receipt_number} - {self.amount}"
