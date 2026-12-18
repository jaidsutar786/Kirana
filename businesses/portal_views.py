from datetime import timedelta

from django.conf import settings
from django.contrib.auth.hashers import check_password, make_password
from django.db import transaction
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.dateparse import parse_date
from rest_framework import serializers, status
from rest_framework.exceptions import AuthenticationFailed, ValidationError
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.phone import normalize_indian_mobile
from accounts.permissions import IsApprovedShopkeeper

from .financials import get_customer_account_summary, get_customer_ledger_page
from .models import (
    Customer,
    CustomerPortalAccount,
    CustomerPortalInvitation,
    CustomerPortalLink,
    CustomerPortalSession,
)
from .permissions import get_accessible_business
from .portal_security import (
    consume_throttle,
    fingerprint_mobile,
    generate_invitation_token,
    hash_invitation_token,
    ip_fingerprint,
)
from .portal_serializers import (
    PortalPINLoginSerializer,
    PortalPINSetupSerializer,
    PortalProfileSerializer,
)
from .portal_tokens import (
    CustomerPortalJWTAuthentication,
    CustomerPortalRefreshToken,
    create_portal_tokens,
    rotate_portal_refresh,
)

DUMMY_PIN_HASH = make_password("customer-portal-nonexistent-account")


def _locale_mobile(value):
    try:
        return normalize_indian_mobile(value)
    except serializers.ValidationError:
        return None


def _expire_invitation(invitation):
    if invitation.status != CustomerPortalInvitation.Status.PENDING:
        return invitation
    if invitation.expires_at > timezone.now():
        return invitation
    invitation.status = CustomerPortalInvitation.Status.EXPIRED
    invitation.save(update_fields=["status", "updated_at"])
    CustomerPortalLink.objects.filter(
        customer=invitation.customer,
        status=CustomerPortalLink.Status.PENDING,
        portal_account__isnull=True,
    ).update(status=CustomerPortalLink.Status.REVOKED, revoked_at=timezone.now())
    return invitation


def _shop_summary(link):
    customer = link.customer
    business = customer.business
    summary = get_customer_account_summary(business, customer)
    return {
        "id": str(link.pk),
        "business_name": business.business_name,
        "contact_number": business.contact_number,
        "customer_name": customer.name,
        "summary": {
            "purchases_total": summary["purchases_total"],
            "payments_total": summary["payments_total"],
            "outstanding_amount": summary["outstanding_amount"],
            "customer_advance": summary["customer_advance"],
            "account_status": summary["account_status"],
            "last_transaction_date": summary["last_transaction_date"],
        },
    }


def _active_links(account):
    return (
        CustomerPortalLink.objects.filter(
            portal_account=account,
            status=CustomerPortalLink.Status.ACTIVE,
            customer__is_active=True,
            customer__business__is_active=True,
        )
        .select_related("customer", "customer__business")
        .order_by("customer__business__business_name", "id")
    )


def _account_profile(account):
    return {
        "mobile_number": account.mobile_number,
        "display_name": account.display_name,
        "has_pin": bool(account.pin_hash),
        "shops": [_shop_summary(link) for link in _active_links(account)],
    }


def _portal_link(account, link_id):
    return get_object_or_404(
        _active_links(account),
        pk=link_id,
    )


def _query_date(params, key):
    raw = params.get(key, "")
    if not raw:
        return None
    value = parse_date(raw)
    if value is None:
        raise ValidationError({key: "Enter a valid date in YYYY-MM-DD format."})
    return value


def _pagination(params):
    try:
        page = int(params.get("page", "1"))
        page_size = int(params.get("page_size", "20"))
    except (TypeError, ValueError) as error:
        raise ValidationError({"page": "Page and page_size must be whole numbers."}) from error
    if page < 1:
        raise ValidationError({"page": "Page must be at least 1."})
    if page_size < 1 or page_size > 100:
        raise ValidationError({"page_size": "Page size must be between 1 and 100."})
    return page, page_size


def _portal_cookie(response, refresh_token):
    response.set_cookie(
        settings.CUSTOMER_PORTAL_REFRESH_COOKIE_NAME,
        refresh_token,
        max_age=int(CustomerPortalRefreshToken.lifetime.total_seconds()),
        path=settings.CUSTOMER_PORTAL_REFRESH_COOKIE_PATH,
        secure=settings.CUSTOMER_PORTAL_REFRESH_COOKIE_SECURE,
        httponly=settings.CUSTOMER_PORTAL_REFRESH_COOKIE_HTTPONLY,
        samesite=settings.CUSTOMER_PORTAL_REFRESH_COOKIE_SAMESITE,
    )


def _clear_portal_cookie(response):
    response.delete_cookie(
        settings.CUSTOMER_PORTAL_REFRESH_COOKIE_NAME,
        path=settings.CUSTOMER_PORTAL_REFRESH_COOKIE_PATH,
        samesite=settings.CUSTOMER_PORTAL_REFRESH_COOKIE_SAMESITE,
    )


def _portal_authenticated_response(account):
    account.last_login = timezone.now()
    account.save(update_fields=["last_login", "updated_at"])
    _, access, refresh = create_portal_tokens(account)
    response = Response({"access": access, "account": _account_profile(account)})
    _portal_cookie(response, refresh)
    return response


def _activate_access_invitation(invitation, account):
    link = CustomerPortalLink.objects.select_for_update().filter(
        customer=invitation.customer,
    ).first()
    if not link or link.status != CustomerPortalLink.Status.PENDING or link.portal_account_id:
        return None
    link.portal_account = account
    link.status = CustomerPortalLink.Status.ACTIVE
    link.linked_at = timezone.now()
    link.revoked_at = None
    link.save(update_fields=[
        "portal_account", "status", "linked_at", "revoked_at", "updated_at",
    ])
    invitation.status = CustomerPortalInvitation.Status.ACCEPTED
    invitation.accepted_by = account
    invitation.accepted_at = timezone.now()
    invitation.save(update_fields=[
        "status", "accepted_by", "accepted_at", "updated_at",
    ])
    return link


class PortalAuthenticatedView(APIView):
    authentication_classes = [CustomerPortalJWTAuthentication]
    permission_classes = [IsAuthenticated]


class PortalPINLoginView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]

    def post(self, request):
        serializer = PortalPINLoginSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        mobile = serializer.validated_data["mobile_number"]
        with transaction.atomic():
            account = CustomerPortalAccount.objects.select_for_update().filter(
                mobile_number=mobile,
            ).first()
            pin_hash = (
                account.pin_hash
                if account and account.is_active and account.pin_hash
                else DUMMY_PIN_HASH
            )
            pin_matches = check_password(serializer.validated_data["pin"], pin_hash)
            if account and account.is_active and account.pin_hash and pin_matches:
                return _portal_authenticated_response(account)

            mobile_allowed = consume_throttle(
                "PINMOB",
                fingerprint_mobile(mobile),
                settings.CUSTOMER_PORTAL_PIN_MAX_MOBILE_ATTEMPTS,
            )
            ip_allowed = consume_throttle(
                "PINIP",
                ip_fingerprint(request),
                settings.CUSTOMER_PORTAL_PIN_MAX_IP_ATTEMPTS,
            )
            if not mobile_allowed or not ip_allowed:
                return Response(
                    {"detail": "Too many incorrect PIN attempts. Try again later."},
                    status=status.HTTP_429_TOO_MANY_REQUESTS,
                )
            return Response(
                {"detail": "Mobile number or PIN is incorrect."},
                status=status.HTTP_401_UNAUTHORIZED,
            )


class PortalRefreshView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]

    def post(self, request):
        refresh_value = request.COOKIES.get(settings.CUSTOMER_PORTAL_REFRESH_COOKIE_NAME)
        if not refresh_value:
            return Response({"detail": "Refresh token is missing."}, status=401)
        try:
            with transaction.atomic():
                session, access, next_refresh = rotate_portal_refresh(refresh_value)
        except AuthenticationFailed as error:
            response = Response({"detail": str(error.detail)}, status=401)
            _clear_portal_cookie(response)
            return response
        response = Response({"access": access})
        _portal_cookie(response, next_refresh)
        return response


class PortalLogoutView(PortalAuthenticatedView):
    def post(self, request):
        CustomerPortalSession.objects.filter(
            pk=request.auth["session_id"],
            portal_account=request.user,
            revoked_at__isnull=True,
        ).update(revoked_at=timezone.now())
        response = Response(status=status.HTTP_204_NO_CONTENT)
        _clear_portal_cookie(response)
        return response


class PortalMeView(PortalAuthenticatedView):
    def get(self, request):
        return Response(_account_profile(request.user))


class PortalPINSetupView(PortalAuthenticatedView):
    def post(self, request):
        serializer = PortalPINSetupSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        with transaction.atomic():
            account = CustomerPortalAccount.objects.select_for_update().get(pk=request.user.pk)
            if account.pin_hash:
                return Response({"detail": "A PIN is already set."}, status=status.HTTP_409_CONFLICT)
            account.pin_hash = make_password(serializer.validated_data["pin"])
            account.save(update_fields=["pin_hash", "updated_at"])
        return Response({"has_pin": True})


class PortalShopsView(PortalAuthenticatedView):
    def get(self, request):
        return Response({"results": [_shop_summary(link) for link in _active_links(request.user)]})


class PortalShopDetailView(PortalAuthenticatedView):
    def get(self, request, shop_link_id):
        link = _portal_link(request.user, shop_link_id)
        result = _shop_summary(link)
        result["business_address"] = link.customer.business.address
        return Response(result)


class PortalShopLedgerView(PortalAuthenticatedView):
    transaction_type = None

    def get(self, request, shop_link_id):
        link = _portal_link(request.user, shop_link_id)
        start_date = _query_date(request.query_params, "start_date")
        end_date = _query_date(request.query_params, "end_date")
        if start_date and end_date and start_date > end_date:
            raise ValidationError({"start_date": "Start date cannot be after end date."})
        page, page_size = _pagination(request.query_params)
        transaction_type = self.transaction_type
        requested_type = request.query_params.get("transaction_type")
        if self.transaction_type is None and requested_type:
            if requested_type not in {"PURCHASE", "PAYMENT"}:
                raise ValidationError({"transaction_type": "Choose PURCHASE or PAYMENT."})
            transaction_type = requested_type
        result = get_customer_ledger_page(
            link.customer.business,
            link.customer,
            start_date=start_date,
            end_date=end_date,
            transaction_type=transaction_type,
            page=page,
            page_size=page_size,
        )
        return Response(result)


class PortalPurchasesView(PortalShopLedgerView):
    transaction_type = "PURCHASE"


class PortalPaymentsView(PortalShopLedgerView):
    transaction_type = "PAYMENT"


class PortalTransactionDetailView(PortalAuthenticatedView):
    def get(self, request, shop_link_id, transaction_id):
        link = _portal_link(request.user, shop_link_id)
        customer = link.customer
        transaction_record = None
        if request.query_params.get("type") == "PAYMENT":
            transaction_record = customer.payments.filter(pk=transaction_id).first()
        elif request.query_params.get("type") == "PURCHASE":
            transaction_record = customer.khata_entries.filter(pk=transaction_id).first()
        else:
            transaction_record = customer.payments.filter(pk=transaction_id).first()
            if not transaction_record:
                transaction_record = customer.khata_entries.filter(pk=transaction_id).first()
        if not transaction_record:
            return Response({"detail": "Transaction not found."}, status=404)
        is_payment = hasattr(transaction_record, "receipt_number")
        result = {
            "transaction_id": str(transaction_record.pk),
            "transaction_type": "PAYMENT" if is_payment else "PURCHASE",
            "transaction_date": transaction_record.payment_date if is_payment else transaction_record.entry_date,
            "description": transaction_record.notes if is_payment else transaction_record.description,
            "status": transaction_record.status,
        }
        if is_payment:
            result.update({
                "amount": transaction_record.amount,
                "receipt_number": transaction_record.receipt_number,
                "payment_method": transaction_record.payment_method,
            })
        else:
            result.update({
                "amount": transaction_record.total_amount,
                "entry_mode": transaction_record.entry_mode,
                "items": list(transaction_record.items.values(
                    "item_name", "quantity", "unit", "unit_price", "line_total",
                )),
            })
        return Response(result)


class PortalProfileView(PortalAuthenticatedView):
    def get(self, request):
        return Response({
            "mobile_number": request.user.mobile_number,
            "display_name": request.user.display_name,
            "has_pin": bool(request.user.pin_hash),
        })

    def patch(self, request):
        serializer = PortalProfileSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        request.user.display_name = serializer.validated_data["display_name"]
        request.user.save(update_fields=["display_name", "updated_at"])
        return self.get(request)


class CustomerPortalInvitationsView(APIView):
    permission_classes = [IsApprovedShopkeeper]

    def _customer(self, request, business_id, customer_id):
        business = get_accessible_business(request.user, business_id)
        return business, get_object_or_404(
            Customer.objects.select_related("business").filter(
                business=business,
                is_active=True,
            ),
            pk=customer_id,
        )

    def get(self, request, business_id, customer_id):
        business, customer = self._customer(request, business_id, customer_id)
        invitations = CustomerPortalInvitation.objects.filter(
            business=business,
            customer=customer,
        ).order_by("-created_at")
        for invitation in invitations.filter(status=CustomerPortalInvitation.Status.PENDING):
            _expire_invitation(invitation)
        return Response({
            "results": [
                {
                    "id": str(invitation.pk),
                    "status": invitation.status,
                    "expires_at": invitation.expires_at,
                    "created_at": invitation.created_at,
                    "accepted_at": invitation.accepted_at,
                    "purpose": invitation.purpose,
                    "portal_access_status": (
                        CustomerPortalLink.objects.filter(customer=customer)
                        .values_list("status", flat=True)
                        .first()
                    ),
                }
                for invitation in invitations
            ]
        })

    def post(self, request, business_id, customer_id):
        business, customer = self._customer(request, business_id, customer_id)
        mobile = _locale_mobile(customer.mobile_number)
        if not mobile:
            return Response(
                {"detail": "Add a valid Indian mobile number to this customer before inviting them."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        now = timezone.now()
        with transaction.atomic():
            Customer.objects.select_for_update().get(pk=customer.pk)
            link = CustomerPortalLink.objects.select_for_update().filter(customer=customer).first()
            if link and link.portal_account_id:
                if link.status == CustomerPortalLink.Status.ACTIVE:
                    return Response({"detail": "This customer already has active portal access."}, status=409)
                if link.status != CustomerPortalLink.Status.REVOKED:
                    return Response({"detail": "This customer record is already linked to a portal account."}, status=409)
                link.portal_account = None

            pending = CustomerPortalInvitation.objects.select_for_update().filter(
                customer=customer,
                status=CustomerPortalInvitation.Status.PENDING,
            ).first()
            if pending:
                if pending.expires_at > now:
                    return Response(self._invitation_data(pending, None), status=200)
                _expire_invitation(pending)

            if link:
                link.status = CustomerPortalLink.Status.PENDING
                link.revoked_at = None
                link.save(update_fields=["portal_account", "status", "revoked_at", "updated_at"])
            else:
                link = CustomerPortalLink.objects.create(
                    customer=customer,
                    status=CustomerPortalLink.Status.PENDING,
                )

            raw_token = generate_invitation_token()
            invitation = CustomerPortalInvitation.objects.create(
                customer=customer,
                business=business,
                token_hash=hash_invitation_token(raw_token),
                purpose=CustomerPortalInvitation.Purpose.ACCESS,
                expires_at=now + timedelta(seconds=settings.CUSTOMER_PORTAL_INVITATION_TTL_SECONDS),
                created_by=request.user,
            )
            invitation_url = f"{settings.FRONTEND_URL}/customer/invitation/{raw_token}"

        return Response(self._invitation_data(invitation, invitation_url), status=status.HTTP_201_CREATED)

    @staticmethod
    def _invitation_data(invitation, invitation_url):
        result = {
            "id": str(invitation.pk),
            "status": invitation.status,
            "purpose": invitation.purpose,
            "expires_at": invitation.expires_at,
            "expires_in_seconds": settings.CUSTOMER_PORTAL_INVITATION_TTL_SECONDS,
            "created_at": invitation.created_at,
        }
        if invitation_url:
            result["invitation_url"] = invitation_url
        return result


class CustomerPortalPINResetInvitationView(CustomerPortalInvitationsView):
    def post(self, request, business_id, customer_id):
        business, customer = self._customer(request, business_id, customer_id)
        mobile = _locale_mobile(customer.mobile_number)
        if not mobile:
            return Response(
                {"detail": "Add a valid Indian mobile number to this customer before resetting their PIN."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        now = timezone.now()
        with transaction.atomic():
            Customer.objects.select_for_update().get(pk=customer.pk)
            account = CustomerPortalAccount.objects.select_for_update().filter(
                mobile_number=mobile,
                is_active=True,
            ).first()
            link = CustomerPortalLink.objects.select_for_update().filter(
                customer=customer,
                portal_account=account,
                status=CustomerPortalLink.Status.ACTIVE,
            ).first() if account else None
            if not link:
                return Response(
                    {"detail": "This customer does not have active portal access."},
                    status=status.HTTP_409_CONFLICT,
                )
            pending = CustomerPortalInvitation.objects.select_for_update().filter(
                customer=customer,
                status=CustomerPortalInvitation.Status.PENDING,
            ).first()
            if pending:
                if pending.expires_at > now:
                    return Response(
                        {"detail": "Revoke the pending invitation before creating a PIN reset QR."},
                        status=status.HTTP_409_CONFLICT,
                    )
                _expire_invitation(pending)

            raw_token = generate_invitation_token()
            invitation = CustomerPortalInvitation.objects.create(
                customer=customer,
                business=business,
                token_hash=hash_invitation_token(raw_token),
                purpose=CustomerPortalInvitation.Purpose.PIN_RESET,
                expires_at=now + timedelta(seconds=settings.CUSTOMER_PORTAL_INVITATION_TTL_SECONDS),
                created_by=request.user,
            )
            invitation_url = f"{settings.FRONTEND_URL}/customer/invitation/{raw_token}"
        return Response(self._invitation_data(invitation, invitation_url), status=status.HTTP_201_CREATED)


class CustomerPortalInvitationRevokeView(APIView):
    permission_classes = [IsApprovedShopkeeper]

    def post(self, request, business_id, invitation_id):
        business = get_accessible_business(request.user, business_id)
        with transaction.atomic():
            invitation = get_object_or_404(
                CustomerPortalInvitation.objects.select_for_update().filter(business=business),
                pk=invitation_id,
            )
            if invitation.status != CustomerPortalInvitation.Status.PENDING:
                return Response({"detail": "Only a pending invitation can be revoked."}, status=400)
            if invitation.expires_at <= timezone.now():
                invitation.status = CustomerPortalInvitation.Status.EXPIRED
            else:
                invitation.status = CustomerPortalInvitation.Status.REVOKED
            invitation.save(update_fields=["status", "updated_at"])
            CustomerPortalLink.objects.filter(
                customer=invitation.customer,
                status=CustomerPortalLink.Status.PENDING,
                portal_account__isnull=True,
            ).update(status=CustomerPortalLink.Status.REVOKED, revoked_at=timezone.now())
        return Response({"id": str(invitation.pk), "status": invitation.status})


class CustomerPortalLinkRevokeView(APIView):
    permission_classes = [IsApprovedShopkeeper]

    def post(self, request, business_id, customer_id):
        business = get_accessible_business(request.user, business_id)
        with transaction.atomic():
            link = get_object_or_404(
                CustomerPortalLink.objects.select_for_update().filter(
                    customer__business=business,
                    customer_id=customer_id,
                ),
            )
            if link.status != CustomerPortalLink.Status.ACTIVE:
                return Response({"detail": "This customer does not have active portal access."}, status=400)
            link.status = CustomerPortalLink.Status.REVOKED
            link.revoked_at = timezone.now()
            link.save(update_fields=["status", "revoked_at", "updated_at"])
            CustomerPortalInvitation.objects.filter(
                customer=link.customer,
                purpose=CustomerPortalInvitation.Purpose.PIN_RESET,
                status=CustomerPortalInvitation.Status.PENDING,
            ).update(
                status=CustomerPortalInvitation.Status.REVOKED,
                updated_at=timezone.now(),
            )
        return Response({"id": str(link.pk), "status": link.status})


class CustomerPortalInvitationDetailView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]

    def get(self, request, token):
        invitation = CustomerPortalInvitation.objects.select_related(
            "business", "customer",
        ).filter(token_hash=hash_invitation_token(token)).first()
        if not invitation:
            return Response({"detail": "Invitation is invalid or expired."}, status=404)
        invitation = _expire_invitation(invitation)
        if invitation.status != CustomerPortalInvitation.Status.PENDING:
            return Response({"detail": "Invitation is invalid or expired."}, status=410)
        return Response({
            "business_name": invitation.business.business_name,
            "customer_name": invitation.customer.name,
            "expires_at": invitation.expires_at,
            "purpose": invitation.purpose,
            "mobile_hint": f"••••••{invitation.customer.mobile_number[-4:]}",
        })


class CustomerPortalInvitationSetupView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]

    def post(self, request, token):
        serializer = PortalPINSetupSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        with transaction.atomic():
            invitation = (
                CustomerPortalInvitation.objects.select_for_update()
                .select_related("customer", "business")
                .filter(token_hash=hash_invitation_token(token))
                .first()
            )
            if not invitation:
                return Response({"detail": "Invitation is invalid or expired."}, status=404)
            _expire_invitation(invitation)
            if invitation.status != CustomerPortalInvitation.Status.PENDING:
                return Response({"detail": "Invitation is invalid or expired."}, status=410)
            if invitation.purpose != CustomerPortalInvitation.Purpose.ACCESS:
                return Response({"detail": "Use the PIN reset form for this QR code."}, status=400)
            if not invitation.customer.is_active or not invitation.business.is_active:
                return Response({"detail": "This customer account is no longer available."}, status=410)
            mobile = _locale_mobile(invitation.customer.mobile_number)
            if not mobile:
                return Response({"detail": "This customer account has no valid mobile number."}, status=410)
            link = CustomerPortalLink.objects.select_for_update().filter(
                customer=invitation.customer,
                status=CustomerPortalLink.Status.PENDING,
                portal_account__isnull=True,
            ).first()
            if not link:
                return Response({"detail": "This invitation can no longer be accepted."}, status=409)

            account, _ = CustomerPortalAccount.objects.get_or_create(mobile_number=mobile)
            account = CustomerPortalAccount.objects.select_for_update().get(pk=account.pk)
            if not account.is_active:
                return Response({"detail": "This customer portal account is inactive."}, status=403)
            if account.pin_hash:
                return Response(
                    {
                        "code": "portal_account_exists",
                        "detail": "An account already exists. Sign in with its PIN, then accept the invitation.",
                    },
                    status=409,
                )
            account.pin_hash = make_password(serializer.validated_data["pin"])
            account.save(update_fields=["pin_hash", "updated_at"])
            link = _activate_access_invitation(invitation, account)
            if not link:
                transaction.set_rollback(True)
                return Response({"detail": "This invitation can no longer be accepted."}, status=409)
            return _portal_authenticated_response(account)


class CustomerPortalInvitationPINResetView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]

    def post(self, request, token):
        serializer = PortalPINSetupSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        with transaction.atomic():
            invitation = (
                CustomerPortalInvitation.objects.select_for_update()
                .select_related("customer", "business")
                .filter(token_hash=hash_invitation_token(token))
                .first()
            )
            if not invitation:
                return Response({"detail": "PIN reset QR is invalid or expired."}, status=404)
            _expire_invitation(invitation)
            if invitation.status != CustomerPortalInvitation.Status.PENDING:
                return Response({"detail": "PIN reset QR is invalid or expired."}, status=410)
            if invitation.purpose != CustomerPortalInvitation.Purpose.PIN_RESET:
                return Response({"detail": "Use the account setup form for this invitation."}, status=400)
            if not invitation.customer.is_active or not invitation.business.is_active:
                return Response({"detail": "This customer account is no longer available."}, status=410)
            mobile = _locale_mobile(invitation.customer.mobile_number)
            account = CustomerPortalAccount.objects.select_for_update().filter(
                mobile_number=mobile,
                is_active=True,
            ).first() if mobile else None
            link = CustomerPortalLink.objects.select_for_update().filter(
                customer=invitation.customer,
                portal_account=account,
                status=CustomerPortalLink.Status.ACTIVE,
            ).first() if account else None
            if not link:
                return Response({"detail": "This customer no longer has active portal access."}, status=409)

            account.pin_hash = make_password(serializer.validated_data["pin"])
            account.save(update_fields=["pin_hash", "updated_at"])
            now = timezone.now()
            CustomerPortalSession.objects.filter(
                portal_account=account,
                revoked_at__isnull=True,
            ).update(revoked_at=now)
            invitation.status = CustomerPortalInvitation.Status.ACCEPTED
            invitation.accepted_by = account
            invitation.accepted_at = now
            invitation.save(update_fields=[
                "status", "accepted_by", "accepted_at", "updated_at",
            ])
            return _portal_authenticated_response(account)


class CustomerPortalInvitationAcceptView(PortalAuthenticatedView):
    def post(self, request, token):
        with transaction.atomic():
            invitation = (
                CustomerPortalInvitation.objects.select_for_update()
                .select_related("customer", "business")
                .filter(token_hash=hash_invitation_token(token))
                .first()
            )
            if not invitation:
                return Response({"detail": "Invitation is invalid or expired."}, status=404)
            _expire_invitation(invitation)
            if invitation.status != CustomerPortalInvitation.Status.PENDING:
                return Response({"detail": "Invitation is invalid or expired."}, status=410)
            if invitation.purpose != CustomerPortalInvitation.Purpose.ACCESS:
                return Response({"detail": "Use the PIN reset form for this QR code."}, status=400)
            if not invitation.customer.is_active or not invitation.business.is_active:
                return Response({"detail": "This customer account is no longer available."}, status=410)
            if _locale_mobile(invitation.customer.mobile_number) != request.user.mobile_number:
                return Response(
                    {"detail": "Sign in with the mobile number this shop invited."},
                    status=403,
                )
            link = _activate_access_invitation(invitation, request.user)
            if not link:
                return Response({"detail": "This invitation can no longer be accepted."}, status=409)
        return Response({"shop": _shop_summary(link)})
