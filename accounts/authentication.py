from rest_framework.exceptions import AuthenticationFailed
from rest_framework_simplejwt.authentication import JWTAuthentication


class AccountJWTAuthentication(JWTAuthentication):
    def get_user(self, validated_token):
        user = super().get_user(validated_token)
        if validated_token.get("auth_version", 0) != user.auth_token_version:
            raise AuthenticationFailed("Token is no longer valid.", code="token_not_valid")
        return user
