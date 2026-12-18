from uuid import UUID

from django.db import transaction
from django.db.models import Count, Q, Sum
from django.utils.dateparse import parse_date
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import generics, status
from rest_framework.exceptions import ValidationError
from rest_framework.pagination import PageNumberPagination
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.permissions import IsApprovedShopkeeper
from branches.models import BusinessBranch

from .financials import (
    get_business_payment_summary,
    get_customer_account_summary,
    get_customer_ledger_page,
)
from .models import Business, BusinessType, Customer, KhataEntry, Payment
from .permissions import IsBusinessOwnerOrAdmin, get_accessible_business
from .serializers import (
    BusinessBranchSerializer,
    BusinessSerializer,
    BusinessTypeSerializer,
    CustomerSerializer,
    KhataEntrySerializer,
    PaymentSerializer,
)


class BusinessTypeListView(generics.ListAPIView):
    permission_classes = [AllowAny]
    serializer_class = BusinessTypeSerializer
    queryset = BusinessType.objects.filter(is_active=True)


class BusinessListCreateView(generics.ListCreateAPIView):
    permission_classes = [IsApprovedShopkeeper]
    serializer_class = BusinessSerializer

    def get_queryset(self):
        return (
            Business.objects.filter(
                memberships__user=self.request.user,
                memberships__is_active=True,
                is_active=True,
            )
            .select_related("business_type", "owner")
            .distinct()
        )


class BusinessDetailView(generics.RetrieveUpdateAPIView):
    permission_classes = [IsApprovedShopkeeper, IsBusinessOwnerOrAdmin]
    serializer_class = BusinessSerializer
    http_method_names = ["get", "patch", "head", "options"]

    def get_queryset(self):
        return (
            Business.objects.filter(
                memberships__user=self.request.user,
                memberships__is_active=True,
                is_active=True,
            )
            .select_related("business_type", "owner")
            .distinct()
        )


class BusinessBranchListView(generics.ListAPIView):
    permission_classes = [IsApprovedShopkeeper]
    serializer_class = BusinessBranchSerializer

    def get_queryset(self):
        business = get_accessible_business(self.request.user, self.kwargs["business_id"])
        return BusinessBranch.objects.filter(business=business, is_active=True)


class CustomerPagination(PageNumberPagination):
    page_size = 20
    page_size_query_param = "page_size"
    max_page_size = 100


class CustomerBusinessMixin:
    def get_business(self):
        if not hasattr(self, "_business"):
            self._business = get_accessible_business(
                self.request.user,
                self.kwargs["business_id"],
            )
        return self._business


def lock_customer_business(business):
    return get_object_or_404(
        Business.objects.select_for_update().filter(is_active=True),
        pk=business.pk,
    )


def duplicate_mobile_response(serializer, business):
    mobile_number = serializer.validated_data.get("mobile_number", "")
    confirmed = serializer.validated_data.pop("confirm_duplicate", False)
    if not mobile_number or confirmed:
        return None

    duplicates = Customer.objects.filter(
        business=business,
        mobile_number=mobile_number,
    )
    if serializer.instance:
        duplicates = duplicates.exclude(pk=serializer.instance.pk)
    duplicates = list(duplicates.order_by("-created_at")[:5])
    if not duplicates:
        return None
    return Response(
        {
            "code": "duplicate_mobile",
            "detail": (
                "A customer with this mobile number already exists in this "
                "business. Continue only if this is a different customer."
            ),
            "duplicates": [
                {
                    "id": str(customer.pk),
                    "name": customer.name,
                    "mobile_number": customer.mobile_number,
                }
                for customer in duplicates
            ],
        },
        status=status.HTTP_409_CONFLICT,
    )


class CustomerListCreateView(CustomerBusinessMixin, generics.ListCreateAPIView):
    permission_classes = [IsApprovedShopkeeper]
    serializer_class = CustomerSerializer
    pagination_class = CustomerPagination

    def get_queryset(self):
        queryset = Customer.objects.filter(business=self.get_business())
        customer_status = self.request.query_params.get("status", "active").lower()
        if customer_status not in {"active", "archived"}:
            raise ValidationError({"status": "Use 'active' or 'archived'."})
        queryset = queryset.filter(is_active=(customer_status == "active"))

        search = self.request.query_params.get("search", "").strip()
        if search:
            queryset = queryset.filter(
                Q(name__icontains=search) |
                Q(mobile_number__icontains=search)
            )
        return queryset.select_related("business", "created_by", "updated_by")

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        business = self.get_business()
        with transaction.atomic():
            business = lock_customer_business(business)
            duplicate_response = duplicate_mobile_response(serializer, business)
            if duplicate_response:
                return duplicate_response
            serializer.save(
                business=business,
                created_by=request.user,
                updated_by=request.user,
            )
        headers = self.get_success_headers(serializer.data)
        return Response(serializer.data, status=status.HTTP_201_CREATED, headers=headers)


class CustomerDetailView(CustomerBusinessMixin, generics.RetrieveUpdateAPIView):
    permission_classes = [IsApprovedShopkeeper]
    serializer_class = CustomerSerializer
    lookup_url_kwarg = "customer_id"
    http_method_names = ["get", "patch", "head", "options"]

    def get_queryset(self):
        return Customer.objects.filter(
            business=self.get_business(),
        ).select_related("business", "created_by", "updated_by")

    def partial_update(self, request, *args, **kwargs):
        with transaction.atomic():
            business = lock_customer_business(self.get_business())
            instance = self.get_object()
            serializer = self.get_serializer(instance, data=request.data, partial=True)
            serializer.is_valid(raise_exception=True)
            duplicate_response = duplicate_mobile_response(serializer, business)
            if duplicate_response:
                return duplicate_response
            serializer.save(updated_by=request.user)
        return Response(serializer.data)


class CustomerArchiveRestoreView(CustomerBusinessMixin, APIView):
    permission_classes = [IsApprovedShopkeeper]
    restore = False

    def post(self, request, business_id, customer_id):
        business = self.get_business()
        with transaction.atomic():
            customer = get_object_or_404(
                Customer.objects.select_for_update().filter(business=business),
                pk=customer_id,
            )
            changed = False
            if self.restore and not customer.is_active:
                customer.is_active = True
                customer.archived_at = None
                changed = True
            elif not self.restore and customer.is_active:
                customer.is_active = False
                customer.archived_at = timezone.now()
                changed = True
            if changed:
                customer.updated_by = request.user
                customer.save(
                    update_fields=[
                        "is_active",
                        "archived_at",
                        "updated_by",
                        "updated_at",
                    ]
                )
        return Response(CustomerSerializer(customer).data)


class RestoreCustomerView(CustomerArchiveRestoreView):
    restore = True


class CustomerSummaryView(CustomerBusinessMixin, APIView):
    permission_classes = [IsApprovedShopkeeper]

    def get(self, request, business_id):
        customers = Customer.objects.filter(business=self.get_business())
        today = timezone.localdate()
        return Response(
            {
                "total_active_customers": customers.filter(is_active=True).count(),
                "total_archived_customers": customers.filter(is_active=False).count(),
                "customers_added_today": customers.filter(created_at__date=today).count(),
            }
        )


class KhataPagination(PageNumberPagination):
    page_size = 20
    page_size_query_param = "page_size"
    max_page_size = 100


class KhataBusinessMixin:
    def get_business(self):
        if not hasattr(self, "_khata_business"):
            self._khata_business = get_accessible_business(
                self.request.user,
                self.kwargs["business_id"],
            )
        return self._khata_business

    def get_customer(self):
        customer_id = self.kwargs.get("customer_id")
        if not customer_id:
            return None
        return get_object_or_404(
            Customer.objects.filter(business=self.get_business()),
            pk=customer_id,
        )


def valid_posted_entries(entries):
    return entries.filter(status=KhataEntry.Status.POSTED)


def khata_summary(entries):
    aggregate = valid_posted_entries(entries).aggregate(
        total_amount=Sum("total_amount"),
        entry_count=Count("id"),
    )
    return {
        "total_amount": aggregate["total_amount"] or 0,
        "entry_count": aggregate["entry_count"] or 0,
    }


def parse_optional_date(value, field_name):
    if not value:
        return None
    parsed = parse_date(value)
    if parsed is None:
        raise ValidationError({field_name: "Enter a valid date in YYYY-MM-DD format."})
    return parsed


class KhataEntryListCreateView(KhataBusinessMixin, generics.ListCreateAPIView):
    permission_classes = [IsApprovedShopkeeper]
    serializer_class = KhataEntrySerializer
    pagination_class = KhataPagination

    def get_serializer_context(self):
        context = super().get_serializer_context()
        context["business"] = self.get_business()
        return context

    def get_queryset(self):
        queryset = KhataEntry.objects.filter(
            business=self.get_business()
        ).select_related(
            "customer",
            "created_by",
            "reversed_by",
        ).prefetch_related("items")

        customer_id = self.request.query_params.get("customer_id")
        if customer_id:
            queryset = queryset.filter(customer_id=customer_id)

        start_date = parse_optional_date(
            self.request.query_params.get("start_date"),
            "start_date",
        )
        end_date = parse_optional_date(
            self.request.query_params.get("end_date"),
            "end_date",
        )
        entry_date = parse_optional_date(
            self.request.query_params.get("entry_date"),
            "entry_date",
        )
        if start_date and end_date and start_date > end_date:
            raise ValidationError(
                {"start_date": "Start date cannot be after end date."}
            )
        if start_date:
            queryset = queryset.filter(entry_date__gte=start_date)
        if end_date:
            queryset = queryset.filter(entry_date__lte=end_date)
        if entry_date:
            queryset = queryset.filter(entry_date=entry_date)

        entry_mode = self.request.query_params.get("entry_mode")
        if entry_mode:
            if entry_mode not in KhataEntry.EntryMode.values:
                raise ValidationError(
                    {"entry_mode": "Use QUICK_AMOUNT or ITEM_WISE."}
                )
            queryset = queryset.filter(entry_mode=entry_mode)

        status_filter = self.request.query_params.get("status")
        if status_filter:
            if status_filter not in KhataEntry.Status.values:
                raise ValidationError({"status": "Use POSTED or REVERSED."})
            queryset = queryset.filter(status=status_filter)
        return queryset

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        with transaction.atomic():
            business = get_object_or_404(
                Business.objects.select_for_update().filter(is_active=True),
                pk=self.get_business().pk,
            )
            entry = serializer.save()
        return Response(
            KhataEntrySerializer(entry, context={"business": business, "request": request}).data,
            status=status.HTTP_201_CREATED,
        )


class KhataEntryDetailView(KhataBusinessMixin, generics.RetrieveAPIView):
    permission_classes = [IsApprovedShopkeeper]
    serializer_class = KhataEntrySerializer
    lookup_url_kwarg = "entry_id"

    def get_serializer_context(self):
        context = super().get_serializer_context()
        context["business"] = self.get_business()
        return context

    def get_queryset(self):
        return KhataEntry.objects.filter(
            business=self.get_business()
        ).select_related(
            "customer",
            "created_by",
            "reversed_by",
        ).prefetch_related("items")


class KhataCustomerHistoryView(KhataBusinessMixin, generics.ListAPIView):
    permission_classes = [IsApprovedShopkeeper]
    serializer_class = KhataEntrySerializer
    pagination_class = KhataPagination

    def get_serializer_context(self):
        context = super().get_serializer_context()
        context["business"] = self.get_business()
        return context

    def get_queryset(self):
        queryset = KhataEntry.objects.filter(
            business=self.get_business(),
            customer=self.get_customer(),
        ).select_related(
            "customer",
            "created_by",
            "reversed_by",
        ).prefetch_related("items")
        start_date = parse_optional_date(
            self.request.query_params.get("start_date"),
            "start_date",
        )
        end_date = parse_optional_date(
            self.request.query_params.get("end_date"),
            "end_date",
        )
        if start_date:
            queryset = queryset.filter(entry_date__gte=start_date)
        if end_date:
            queryset = queryset.filter(entry_date__lte=end_date)
        return queryset


class KhataCustomerSummaryView(KhataBusinessMixin, APIView):
    permission_classes = [IsApprovedShopkeeper]

    def get(self, request, business_id, customer_id):
        customer = self.get_customer()
        entries = KhataEntry.objects.filter(
            business=self.get_business(),
            customer=customer,
        )
        start_date = parse_optional_date(request.query_params.get("start_date"), "start_date")
        end_date = parse_optional_date(request.query_params.get("end_date"), "end_date")
        if start_date:
            entries = entries.filter(entry_date__gte=start_date)
        if end_date:
            entries = entries.filter(entry_date__lte=end_date)
        summary = khata_summary(entries)
        return Response({
            "customer_id": str(customer.pk),
            "start_date": start_date.isoformat() if start_date else None,
            "end_date": end_date.isoformat() if end_date else None,
            **summary,
        })


class KhataDailySummaryView(KhataBusinessMixin, APIView):
    permission_classes = [IsApprovedShopkeeper]

    def get(self, request, business_id):
        entry_date = parse_optional_date(
            request.query_params.get("entry_date"),
            "entry_date",
        ) or timezone.localdate()
        entries = KhataEntry.objects.filter(
            business=self.get_business(),
            entry_date=entry_date,
        )
        summary = khata_summary(entries)
        return Response({
            "entry_date": entry_date.isoformat(),
            **summary,
        })


class KhataRangeSummaryView(KhataBusinessMixin, APIView):
    permission_classes = [IsApprovedShopkeeper]

    def get(self, request, business_id):
        start_date = parse_optional_date(request.query_params.get("start_date"), "start_date")
        end_date = parse_optional_date(request.query_params.get("end_date"), "end_date")
        entries = KhataEntry.objects.filter(business=self.get_business())
        if start_date:
            entries = entries.filter(entry_date__gte=start_date)
        if end_date:
            entries = entries.filter(entry_date__lte=end_date)
        if start_date and end_date and start_date > end_date:
            raise ValidationError({"start_date": "Start date cannot be after end date."})
        summary = khata_summary(entries)
        return Response({
            "start_date": start_date.isoformat() if start_date else None,
            "end_date": end_date.isoformat() if end_date else None,
            **summary,
        })


class KhataReverseEntryView(KhataBusinessMixin, APIView):
    permission_classes = [IsApprovedShopkeeper]

    def post(self, request, business_id, entry_id):
        reason = str(request.data.get("reason", "")).strip()
        if not reason:
            raise ValidationError({"reason": "Reversal reason is required."})
        business = self.get_business()
        with transaction.atomic():
            entry = get_object_or_404(
                KhataEntry.objects.select_for_update().filter(business=business),
                pk=entry_id,
            )
            if entry.status == KhataEntry.Status.REVERSED:
                raise ValidationError({"status": "This entry has already been reversed."})
            entry.status = KhataEntry.Status.REVERSED
            entry.reversed_by = request.user
            entry.reversed_at = timezone.now()
            entry.reversal_reason = reason
            entry.save(update_fields=[
                "status",
                "reversed_by",
                "reversed_at",
                "reversal_reason",
                "updated_at",
            ])
        return Response(
            KhataEntrySerializer(entry, context={"business": business, "request": request}).data
        )


class PaymentPagination(PageNumberPagination):
    page_size = 20
    page_size_query_param = "page_size"
    max_page_size = 100


class PaymentListCreateView(KhataBusinessMixin, generics.ListCreateAPIView):
    permission_classes = [IsApprovedShopkeeper]
    serializer_class = PaymentSerializer
    pagination_class = PaymentPagination

    def get_serializer_context(self):
        context = super().get_serializer_context()
        context["business"] = self.get_business()
        return context

    def get_queryset(self):
        queryset = Payment.objects.filter(
            business=self.get_business()
        ).select_related("customer", "received_by", "reversed_by")
        customer_id = self.request.query_params.get("customer_id")
        if customer_id:
            try:
                customer_id = UUID(customer_id)
            except (TypeError, ValueError):
                raise ValidationError({"customer_id": "Enter a valid customer UUID."})
            if not Customer.objects.filter(
                pk=customer_id,
                business=self.get_business(),
            ).exists():
                raise ValidationError({"customer_id": "Customer not found in this business."})
            queryset = queryset.filter(customer_id=customer_id)

        start_date = parse_optional_date(
            self.request.query_params.get("start_date"),
            "start_date",
        )
        end_date = parse_optional_date(
            self.request.query_params.get("end_date"),
            "end_date",
        )
        if start_date and end_date and start_date > end_date:
            raise ValidationError({"start_date": "Start date cannot be after end date."})
        if start_date:
            queryset = queryset.filter(payment_date__gte=start_date)
        if end_date:
            queryset = queryset.filter(payment_date__lte=end_date)

        payment_method = self.request.query_params.get("payment_method")
        if payment_method:
            if payment_method not in Payment.Method.values:
                raise ValidationError({"payment_method": "Use a supported payment method."})
            queryset = queryset.filter(payment_method=payment_method)
        payment_status = self.request.query_params.get("status")
        if payment_status:
            if payment_status not in Payment.Status.values:
                raise ValidationError({"status": "Use POSTED or REVERSED."})
            queryset = queryset.filter(status=payment_status)
        search = self.request.query_params.get("search", "").strip()
        if search:
            queryset = queryset.filter(
                Q(customer__name__icontains=search)
                | Q(customer__mobile_number__icontains=search)
                | Q(receipt_number__icontains=search)
                | Q(reference_number__icontains=search)
            )
        return queryset

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        with transaction.atomic():
            business = get_object_or_404(
                Business.objects.select_for_update().filter(is_active=True),
                pk=self.get_business().pk,
            )
            business.payment_sequence += 1
            business.save(update_fields=["payment_sequence", "updated_at"])
            payment = serializer.save(
                business=business,
                received_by=request.user,
                receipt_number=f"PAY-{business.payment_sequence:08d}",
            )
        return Response(
            PaymentSerializer(payment, context={"business": business, "request": request}).data,
            status=status.HTTP_201_CREATED,
        )


class PaymentDetailView(KhataBusinessMixin, generics.RetrieveAPIView):
    permission_classes = [IsApprovedShopkeeper]
    serializer_class = PaymentSerializer
    lookup_url_kwarg = "payment_id"
    http_method_names = ["get", "head", "options"]

    def get_serializer_context(self):
        context = super().get_serializer_context()
        context["business"] = self.get_business()
        return context

    def get_queryset(self):
        return Payment.objects.filter(
            business=self.get_business()
        ).select_related("customer", "received_by", "reversed_by")


class PaymentReverseView(KhataBusinessMixin, APIView):
    permission_classes = [IsApprovedShopkeeper]

    def post(self, request, business_id, payment_id):
        reason = str(request.data.get("reason", "")).strip()
        if not reason:
            raise ValidationError({"reason": "Reversal reason is required."})
        business = self.get_business()
        with transaction.atomic():
            payment = get_object_or_404(
                Payment.objects.select_for_update().filter(business=business),
                pk=payment_id,
            )
            if payment.status == Payment.Status.REVERSED:
                raise ValidationError({"status": "This payment has already been reversed."})
            payment.status = Payment.Status.REVERSED
            payment.reversed_by = request.user
            payment.reversed_at = timezone.now()
            payment.reversal_reason = reason
            payment.save(update_fields=[
                "status",
                "reversed_by",
                "reversed_at",
                "reversal_reason",
                "updated_at",
            ])
        return Response(
            PaymentSerializer(
                payment,
                context={"business": business, "request": request},
            ).data
        )


class CustomerAccountSummaryView(KhataBusinessMixin, APIView):
    permission_classes = [IsApprovedShopkeeper]

    def get(self, request, business_id, customer_id):
        return Response(
            get_customer_account_summary(self.get_business(), self.get_customer())
        )


class CustomerLedgerView(KhataBusinessMixin, APIView):
    permission_classes = [IsApprovedShopkeeper]

    def get(self, request, business_id, customer_id):
        start_date = parse_optional_date(request.query_params.get("start_date"), "start_date")
        end_date = parse_optional_date(request.query_params.get("end_date"), "end_date")
        if start_date and end_date and start_date > end_date:
            raise ValidationError({"start_date": "Start date cannot be after end date."})

        transaction_type = request.query_params.get("type", "").upper()
        if transaction_type and transaction_type not in {"PURCHASE", "PAYMENT"}:
            raise ValidationError({"type": "Use PURCHASE or PAYMENT."})
        try:
            page = int(request.query_params.get("page", "1"))
            page_size = int(request.query_params.get("page_size", "20"))
        except ValueError:
            raise ValidationError({"page": "Page and page_size must be positive integers."})
        if page < 1 or page_size < 1:
            raise ValidationError({"page": "Page and page_size must be positive integers."})
        page_size = min(page_size, 100)
        return Response(
            get_customer_ledger_page(
                self.get_business(),
                self.get_customer(),
                start_date=start_date,
                end_date=end_date,
                transaction_type=transaction_type or None,
                page=page,
                page_size=page_size,
            )
        )


class PaymentSummaryView(KhataBusinessMixin, APIView):
    permission_classes = [IsApprovedShopkeeper]

    def get(self, request, business_id):
        start_date = parse_optional_date(request.query_params.get("start_date"), "start_date")
        end_date = parse_optional_date(request.query_params.get("end_date"), "end_date")
        if start_date and end_date and start_date > end_date:
            raise ValidationError({"start_date": "Start date cannot be after end date."})
        return Response({
            "start_date": start_date.isoformat() if start_date else None,
            "end_date": end_date.isoformat() if end_date else None,
            **get_business_payment_summary(self.get_business(), start_date, end_date),
        })


class DailyPaymentSummaryView(KhataBusinessMixin, APIView):
    permission_classes = [IsApprovedShopkeeper]

    def get(self, request, business_id):
        payment_date = parse_optional_date(
            request.query_params.get("payment_date"),
            "payment_date",
        ) or timezone.localdate()
        return Response({
            "payment_date": payment_date.isoformat(),
            **get_business_payment_summary(
                self.get_business(),
                payment_date,
                payment_date,
            ),
        })
