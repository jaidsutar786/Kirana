from django.conf import settings
from django.contrib.auth import get_user_model, password_validation
from django.core.exceptions import ValidationError as DjangoValidationError
from django.core.mail import send_mail
from django.middleware.csrf import get_token
from django.utils.encoding import force_str
from django.utils.http import urlsafe_base64_decode, urlsafe_base64_encode
from django.views.decorators.csrf import ensure_csrf_cookie, csrf_protect
from django.utils.decorators import method_decorator
from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework_simplejwt.exceptions import TokenError
from rest_framework_simplejwt.settings import api_settings as jwt_api_settings
from rest_framework_simplejwt.tokens import RefreshToken

from .permissions import IsApprovedAccount
from .serializers import (
    EmailLoginSerializer,
    ForgotPasswordSerializer,
    PasswordChangeSerializer,
    PasswordResetSerializer,
    RegistrationSerializer,
    UserProfileSerializer,
)
from .tokens import password_reset_token
from .token_utils import blacklist_all_refresh_tokens

User = get_user_model()
RESET_GENERIC_MESSAGE = "If an account with that email exists, password reset instructions have been sent."
INVALID_RESET_MESSAGE = "This password reset link is invalid or has expired."


def set_refresh_cookie(response, refresh_token):
    response.set_cookie(
        settings.AUTH_REFRESH_COOKIE_NAME,
        str(refresh_token),
        max_age=int(jwt_api_settings.REFRESH_TOKEN_LIFETIME.total_seconds()),
        path=settings.AUTH_REFRESH_COOKIE_PATH,
        secure=settings.AUTH_REFRESH_COOKIE_SECURE,
        httponly=settings.AUTH_REFRESH_COOKIE_HTTPONLY,
        samesite=settings.AUTH_REFRESH_COOKIE_SAMESITE,
    )


def clear_refresh_cookie(response):
    response.delete_cookie(
        settings.AUTH_REFRESH_COOKIE_NAME,
        path=settings.AUTH_REFRESH_COOKIE_PATH,
        samesite=settings.AUTH_REFRESH_COOKIE_SAMESITE,
    )


def auth_response(user, response_status=status.HTTP_200_OK):
    refresh = RefreshToken.for_user(user)
    refresh["auth_version"] = user.auth_token_version
    response = Response(
        {"access": str(refresh.access_token), "user": UserProfileSerializer(user).data},
        status=response_status,
    )
    set_refresh_cookie(response, refresh)
    return response


@method_decorator(ensure_csrf_cookie, name="dispatch")
class CsrfTokenView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]

    def get(self, request):
        return Response({"csrfToken": get_token(request)})


@method_decorator(csrf_protect, name="dispatch")
class RegisterView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]

    def post(self, request):
        serializer = RegistrationSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = serializer.save()
        application = user.shopkeeper_applications.order_by("-submitted_at").first()
        return Response(
            {
                "detail": (
                    "Registration submitted successfully. Your account is "
                    "waiting for Super Admin approval."
                ),
                "status": user.account_status,
                "application_id": str(application.pk),
            },
            status=status.HTTP_201_CREATED,
        )


@method_decorator(csrf_protect, name="dispatch")
class LoginView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]

    def post(self, request):
        serializer = EmailLoginSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        return auth_response(serializer.validated_data["user"])


@method_decorator(csrf_protect, name="dispatch")
class RefreshView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]

    def post(self, request):
        raw_refresh = request.COOKIES.get(settings.AUTH_REFRESH_COOKIE_NAME)
        if not raw_refresh:
            return Response({"detail": "Refresh token is missing or expired."}, status=status.HTTP_401_UNAUTHORIZED)
        try:
            old_refresh = RefreshToken(raw_refresh)
            user_id = old_refresh["user_id"]
            user = User.objects.filter(
                pk=user_id,
                is_active=True,
                account_status=User.AccountStatus.APPROVED,
            ).first()
            if not user:
                return Response({"detail": "Refresh token is missing or expired."}, status=status.HTTP_401_UNAUTHORIZED)
            if old_refresh.get("auth_version", 0) != user.auth_token_version:
                old_refresh.blacklist()
                return Response(
                    {"detail": "Refresh token is invalid or expired."},
                    status=status.HTTP_401_UNAUTHORIZED,
                )
            old_refresh.blacklist()
            new_refresh = RefreshToken.for_user(user)
            new_refresh["auth_version"] = user.auth_token_version
            response = Response({"access": str(new_refresh.access_token)})
            set_refresh_cookie(response, new_refresh)
            return response
        except (TokenError, KeyError):
            return Response({"detail": "Refresh token is invalid or expired."}, status=status.HTTP_401_UNAUTHORIZED)


@method_decorator(csrf_protect, name="dispatch")
class LogoutView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]

    def post(self, request):
        raw_refresh = request.COOKIES.get(settings.AUTH_REFRESH_COOKIE_NAME)
        if raw_refresh:
            try:
                RefreshToken(raw_refresh).blacklist()
            except TokenError:
                pass
        response = Response(status=status.HTTP_204_NO_CONTENT)
        clear_refresh_cookie(response)
        return response


class MeView(APIView):
    permission_classes = [IsApprovedAccount]

    def get(self, request):
        return Response(UserProfileSerializer(request.user).data)


class ChangePasswordView(APIView):
    permission_classes = [IsApprovedAccount]

    def post(self, request):
        serializer = PasswordChangeSerializer(data=request.data, context={"request": request})
        serializer.is_valid(raise_exception=True)
        user = request.user
        user.set_password(serializer.validated_data["new_password"])
        user.save(update_fields=["password", "updated_at"])
        blacklist_all_refresh_tokens(user)
        return Response({"detail": "Password changed successfully."})


@method_decorator(csrf_protect, name="dispatch")
class ForgotPasswordView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]

    def post(self, request):
        serializer = ForgotPasswordSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = User.objects.filter(email__iexact=serializer.validated_data["email"], is_active=True).first()
        if user:
            uid = urlsafe_base64_encode(str(user.pk).encode("utf-8"))
            token = password_reset_token.make_token(user)
            reset_url = f"{settings.FRONTEND_URL}/reset-password?uid={uid}&token={token}"
            send_mail(
                subject="Reset your Kirana password",
                message=f"Use this time-limited link to reset your password:\n\n{reset_url}\n\nIf you did not request this, ignore this email.",
                from_email=settings.DEFAULT_FROM_EMAIL,
                recipient_list=[user.email],
                fail_silently=False,
            )
        return Response({"detail": RESET_GENERIC_MESSAGE})


@method_decorator(csrf_protect, name="dispatch")
class ResetPasswordView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]

    def post(self, request):
        serializer = PasswordResetSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            user_id = force_str(urlsafe_base64_decode(serializer.validated_data["uid"]))
            user = User.objects.filter(pk=user_id, is_active=True).first()
        except (TypeError, ValueError, UnicodeDecodeError):
            user = None
        if not user or not password_reset_token.check_token(user, serializer.validated_data["token"]):
            return Response({"detail": INVALID_RESET_MESSAGE}, status=status.HTTP_400_BAD_REQUEST)
        new_password = serializer.validated_data["new_password"]
        try:
            password_validation.validate_password(new_password, user=user)
        except DjangoValidationError as exc:
            return Response({"new_password": list(exc.messages)}, status=status.HTTP_400_BAD_REQUEST)
        user.set_password(new_password)
        user.save(update_fields=["password", "updated_at"])
        blacklist_all_refresh_tokens(user)
        return Response({"detail": "Password reset successfully."})
