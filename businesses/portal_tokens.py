from datetime import timedelta
from uuid import UUID, uuid4

from django.conf import settings
from django.utils import timezone
from rest_framework.authentication import BaseAuthentication, get_authorization_header
from rest_framework.exceptions import AuthenticationFailed
from rest_framework_simplejwt.settings import api_settings
from rest_framework_simplejwt.tokens import Token
from rest_framework_simplejwt.exceptions import TokenError

from .models import CustomerPortalAccount, CustomerPortalSession


class CustomerPortalAccessToken(Token):
    token_type = "customer_portal"
    lifetime = timedelta(minutes=settings.CUSTOMER_PORTAL_ACCESS_MINUTES)


class CustomerPortalRefreshToken(Token):
    token_type = "customer_portal_refresh"
    lifetime = timedelta(days=settings.CUSTOMER_PORTAL_REFRESH_DAYS)


def create_portal_tokens(account):
    session_id = uuid4()
    refresh = CustomerPortalRefreshToken()
    refresh["portal_account_id"] = str(account.pk)
    refresh["session_id"] = str(session_id)
    refresh_jti = UUID(str(refresh[api_settings.JTI_CLAIM]))
    session = CustomerPortalSession.objects.create(
        id=session_id,
        portal_account=account,
        refresh_jti=refresh_jti,
        expires_at=timezone.now() + CustomerPortalRefreshToken.lifetime,
    )
    access = CustomerPortalAccessToken()
    access["portal_account_id"] = str(account.pk)
    access["session_id"] = str(session.pk)
    return session, str(access), str(refresh)


def rotate_portal_refresh(refresh_value):
    try:
        refresh = CustomerPortalRefreshToken(refresh_value)
        account_id = UUID(str(refresh["portal_account_id"]))
        session_id = UUID(str(refresh["session_id"]))
        jti = UUID(str(refresh[api_settings.JTI_CLAIM]))
    except (TokenError, KeyError, ValueError, TypeError) as error:
        raise AuthenticationFailed("Refresh token is invalid or expired.") from error

    session = (
        CustomerPortalSession.objects.select_for_update()
        .select_related("portal_account")
        .filter(
            pk=session_id,
            portal_account_id=account_id,
            refresh_jti=jti,
            revoked_at__isnull=True,
            expires_at__gt=timezone.now(),
        )
        .first()
    )
    if not session or not session.portal_account.is_active:
        raise AuthenticationFailed("Refresh token is invalid or expired.")

    next_refresh = CustomerPortalRefreshToken()
    next_refresh["portal_account_id"] = str(session.portal_account_id)
    next_refresh["session_id"] = str(session.pk)
    session.refresh_jti = UUID(str(next_refresh[api_settings.JTI_CLAIM]))
    session.expires_at = timezone.now() + CustomerPortalRefreshToken.lifetime
    session.save(update_fields=["refresh_jti", "expires_at"])

    access = CustomerPortalAccessToken()
    access["portal_account_id"] = str(session.portal_account_id)
    access["session_id"] = str(session.pk)
    return session, str(access), str(next_refresh)


class CustomerPortalJWTAuthentication(BaseAuthentication):
    def authenticate_header(self, request):
        return "Bearer"

    def authenticate(self, request):
        header = get_authorization_header(request).split()
        if not header:
            return None
        if len(header) != 2 or header[0].lower() != b"bearer":
            raise AuthenticationFailed("Invalid customer portal authorization header.")
        try:
            token = CustomerPortalAccessToken(header[1].decode("utf-8"))
            account_id = UUID(str(token["portal_account_id"]))
            session_id = UUID(str(token["session_id"]))
        except (TokenError, KeyError, ValueError, TypeError, UnicodeDecodeError) as error:
            raise AuthenticationFailed("Customer portal token is invalid or expired.") from error

        account = CustomerPortalAccount.objects.filter(
            pk=account_id,
            is_active=True,
        ).first()
        session = CustomerPortalSession.objects.filter(
            pk=session_id,
            portal_account_id=account_id,
            revoked_at__isnull=True,
            expires_at__gt=timezone.now(),
        ).first()
        if not account or not session:
            raise AuthenticationFailed("Customer portal session is invalid or expired.")
        return account, token
