import hashlib
import hmac
import secrets
from datetime import datetime, timezone as datetime_timezone

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from .models import CustomerPortalThrottleBucket


def _digest(purpose, value):
    key = settings.SECRET_KEY.encode("utf-8")
    message = f"customer-portal:{purpose}:{value}".encode("utf-8")
    return hmac.new(key, message, hashlib.sha256).hexdigest()


def hash_invitation_token(token):
    return _digest("invitation", token)


def generate_invitation_token():
    return secrets.token_urlsafe(32)


def fingerprint_mobile(mobile_number):
    return _digest("mobile", mobile_number)


def _window_start(now):
    seconds = settings.CUSTOMER_PORTAL_PIN_WINDOW_SECONDS
    epoch = int(now.timestamp())
    return datetime.fromtimestamp(
        epoch - (epoch % seconds),
        tz=datetime_timezone.utc,
    )


def consume_throttle(scope, fingerprint, limit):
    now = timezone.now()
    start = _window_start(now)
    with transaction.atomic():
        bucket, _ = CustomerPortalThrottleBucket.objects.get_or_create(
            scope=scope,
            fingerprint=fingerprint,
            window_start=start,
        )
        bucket = CustomerPortalThrottleBucket.objects.select_for_update().get(pk=bucket.pk)
        if bucket.count >= limit:
            return False
        bucket.count += 1
        bucket.save(update_fields=["count"])
    return True


def ip_fingerprint(request):
    return _digest("ip", request.META.get("REMOTE_ADDR", "unknown"))
