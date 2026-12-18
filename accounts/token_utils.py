from rest_framework_simplejwt.exceptions import TokenError
from rest_framework_simplejwt.tokens import RefreshToken


def blacklist_all_refresh_tokens(user):
    from rest_framework_simplejwt.token_blacklist.models import OutstandingToken

    for outstanding in OutstandingToken.objects.filter(user_id=user.pk).iterator():
        try:
            RefreshToken(outstanding.token).blacklist()
        except (TokenError, KeyError):
            continue
