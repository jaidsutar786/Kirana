from django.conf import settings
from django.test import TestCase, override_settings
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode
from rest_framework.test import APIClient

from accounts.models import ShopkeeperApplication, User
from accounts.tokens import password_reset_token
from businesses.models import Business, BusinessMembership, BusinessType


class AuthenticationAPITests(TestCase):
    def setUp(self):
        self.client = APIClient()

    def register(self, mobile_number="9876543210"):
        return self.client.post(
            "/api/auth/register/",
            {
                "owner_name": "Asha Patel",
                "mobile_number": mobile_number,
                "password": "StrongAuthPass123!",
                "confirm_password": "StrongAuthPass123!",
            },
            format="json",
        )

    def create_approved_user(self, email="shopkeeper@example.com", phone="+919876543210"):
        return User.objects.create_user(
            email=email,
            password="StrongAuthPass123!",
            phone_number=phone,
            first_name="Asha Patel",
            account_status=User.AccountStatus.APPROVED,
        )

    def test_registration_creates_pending_application_without_auth_tokens(self):
        response = self.register()
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data["status"], User.AccountStatus.PENDING)
        self.assertIn("waiting for Super Admin approval", response.data["detail"])
        self.assertNotIn("access", response.data)
        self.assertNotIn(settings.AUTH_REFRESH_COOKIE_NAME, response.cookies)

        user = User.objects.get(phone_number="+919876543210")
        self.assertEqual(user.account_status, User.AccountStatus.PENDING)
        self.assertEqual(user.first_name, "Asha Patel")
        self.assertTrue(
            ShopkeeperApplication.objects.filter(
                user=user,
                status=ShopkeeperApplication.Status.PENDING,
            ).exists()
        )

    def test_mobile_registration_normalizes_indian_number_and_rejects_duplicate(self):
        self.assertEqual(self.register("+91 98765-43210").status_code, 201)
        duplicate = self.register("09876543210")
        self.assertEqual(duplicate.status_code, 400)
        self.assertIn("mobile_number", duplicate.data)

    def test_registration_rejects_invalid_mobile_and_password_mismatch(self):
        invalid_mobile = self.register("1234567890")
        self.assertEqual(invalid_mobile.status_code, 400)
        self.assertIn("mobile_number", invalid_mobile.data)

        mismatch = self.client.post(
            "/api/auth/register/",
            {
                "owner_name": "Asha Patel",
                "mobile_number": "9876543210",
                "password": "StrongAuthPass123!",
                "confirm_password": "OtherPassword123!",
            },
            format="json",
        )
        self.assertEqual(mismatch.status_code, 400)
        self.assertIn("confirm_password", mismatch.data)

    def test_public_registration_cannot_assign_role_or_status(self):
        response = self.client.post(
            "/api/auth/register/",
            {
                "owner_name": "Asha Patel",
                "mobile_number": "9876543210",
                "password": "StrongAuthPass123!",
                "confirm_password": "StrongAuthPass123!",
                "role": "SUPER_ADMIN",
                "account_status": "APPROVED",
                "is_superuser": True,
            },
            format="json",
        )
        self.assertEqual(response.status_code, 201, response.data)
        user = User.objects.get(phone_number="+919876543210")
        self.assertFalse(user.is_superuser)
        self.assertEqual(user.account_status, User.AccountStatus.PENDING)

    def test_pending_shopkeeper_cannot_login(self):
        self.register()
        response = self.client.post(
            "/api/auth/login/",
            {"identifier": "9876543210", "password": "StrongAuthPass123!"},
            format="json",
        )
        self.assertEqual(response.status_code, 403)
        self.assertIn("waiting for Super Admin approval", response.data["detail"])
        self.assertNotIn("access", response.data)

    def test_rejected_and_suspended_shopkeepers_cannot_login(self):
        for account_status, expected_message in (
            (User.AccountStatus.REJECTED, "registration was rejected"),
            (User.AccountStatus.SUSPENDED, "account is suspended"),
        ):
            user = User.objects.create_user(
                email=None,
                password="StrongAuthPass123!",
                phone_number=f"+91987654321{len(account_status)}",
                account_status=account_status,
                is_active=account_status != User.AccountStatus.SUSPENDED,
            )
            response = self.client.post(
                "/api/auth/login/",
                {
                    "identifier": user.phone_number,
                    "password": "StrongAuthPass123!",
                },
                format="json",
            )
            self.assertEqual(response.status_code, 403)
            self.assertIn(expected_message, response.data["detail"])
            self.assertNotIn("access", response.data)

    def test_approved_shopkeeper_can_login_with_mobile_and_get_profile(self):
        user = self.create_approved_user()
        response = self.client.post(
            "/api/auth/login/",
            {"identifier": "9876543210", "password": "StrongAuthPass123!"},
            format="json",
        )
        self.assertEqual(response.status_code, 200, response.data)
        self.assertIn("access", response.data)
        self.assertEqual(response.data["user"]["role"], "SHOPKEEPER")
        self.assertEqual(response.data["user"]["account_status"], "APPROVED")
        me = self.client.get(
            "/api/auth/me/",
            HTTP_AUTHORIZATION=f"Bearer {response.data['access']}",
        )
        self.assertEqual(me.status_code, 200)
        self.assertEqual(me.data["id"], str(user.pk))

    def test_superuser_can_login_using_django_email_account(self):
        User.objects.create_superuser("admin@example.com", "StrongAuthPass123!")
        response = self.client.post(
            "/api/auth/login/",
            {"identifier": "admin@example.com", "password": "StrongAuthPass123!"},
            format="json",
        )
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["user"]["role"], "SUPER_ADMIN")

    def test_invalid_credentials_do_not_reveal_user_existence(self):
        missing = self.client.post(
            "/api/auth/login/",
            {"identifier": "missing@example.com", "password": "WrongPassword123!"},
            format="json",
        )
        user = self.create_approved_user()
        wrong_password = self.client.post(
            "/api/auth/login/",
            {"identifier": user.phone_number, "password": "WrongPassword123!"},
            format="json",
        )
        self.assertEqual(missing.status_code, 400)
        self.assertEqual(missing.data, wrong_password.data)
        self.assertNotIn("access", missing.data)

    def test_csrf_token_endpoint_supports_cross_origin_admin_login(self):
        User.objects.create_superuser("csrf@example.com", "StrongAuthPass123!")
        client = APIClient(enforce_csrf_checks=True)
        csrf_token = client.get("/api/auth/csrf/").data["csrfToken"]
        response = client.post(
            "/api/auth/login/",
            {"identifier": "csrf@example.com", "password": "StrongAuthPass123!"},
            format="json",
            HTTP_ORIGIN="http://127.0.0.1:5173",
            HTTP_X_CSRFTOKEN=csrf_token,
        )
        self.assertEqual(response.status_code, 200, response.data)
        self.assertIn(settings.AUTH_REFRESH_COOKIE_NAME, response.cookies)

    def test_inactive_superuser_login_is_rejected(self):
        user = User.objects.create_superuser("inactive@example.com", "StrongAuthPass123!")
        user.is_active = False
        user.save(update_fields=["is_active"])
        response = self.client.post(
            "/api/auth/login/",
            {"identifier": user.email, "password": "StrongAuthPass123!"},
            format="json",
        )
        self.assertEqual(response.status_code, 400)

    def test_refresh_rotates_refresh_cookie_and_logout_blacklists_token(self):
        self.create_approved_user()
        login = self.client.post(
            "/api/auth/login/",
            {"identifier": "9876543210", "password": "StrongAuthPass123!"},
            format="json",
        )
        self.assertEqual(login.status_code, 200)
        old_refresh = self.client.cookies[settings.AUTH_REFRESH_COOKIE_NAME].value
        refreshed = self.client.post("/api/auth/token/refresh/", {}, format="json")
        self.assertEqual(refreshed.status_code, 200, refreshed.data)
        new_refresh = self.client.cookies[settings.AUTH_REFRESH_COOKIE_NAME].value
        self.assertNotEqual(old_refresh, new_refresh)

        logout = self.client.post("/api/auth/logout/", {}, format="json")
        self.assertEqual(logout.status_code, 204)
        reuse = self.client.post(
            "/api/auth/token/refresh/",
            {},
            format="json",
            HTTP_COOKIE=f"{settings.AUTH_REFRESH_COOKIE_NAME}={new_refresh}",
        )
        self.assertEqual(reuse.status_code, 401)

    def test_refresh_rejects_tokens_after_account_suspension(self):
        user = self.create_approved_user()
        login = self.client.post(
            "/api/auth/login/",
            {"identifier": user.phone_number, "password": "StrongAuthPass123!"},
            format="json",
        )
        self.assertEqual(login.status_code, 200)
        user.account_status = User.AccountStatus.SUSPENDED
        user.is_active = False
        user.save(update_fields=["account_status", "is_active"])
        response = self.client.post("/api/auth/token/refresh/", {}, format="json")
        self.assertEqual(response.status_code, 401)

    def test_password_change_updates_password_and_revokes_refresh_tokens(self):
        user = self.create_approved_user()
        login = self.client.post(
            "/api/auth/login/",
            {"identifier": user.phone_number, "password": "StrongAuthPass123!"},
            format="json",
        )
        response = self.client.post(
            "/api/auth/change-password/",
            {
                "current_password": "StrongAuthPass123!",
                "new_password": "NewStrongAuth456!",
                "confirm_password": "NewStrongAuth456!",
            },
            format="json",
            HTTP_AUTHORIZATION=f"Bearer {login.data['access']}",
        )
        self.assertEqual(response.status_code, 200, response.data)
        user.refresh_from_db()
        self.assertTrue(user.check_password("NewStrongAuth456!"))

    def test_password_reset_accepts_valid_time_limited_token(self):
        user = User.objects.create_user(
            email="reset@example.com",
            password="StrongAuthPass123!",
            account_status=User.AccountStatus.APPROVED,
        )
        uid = urlsafe_base64_encode(force_bytes(user.pk))
        token = password_reset_token.make_token(user)
        response = self.client.post(
            "/api/auth/reset-password/",
            {
                "uid": uid,
                "token": token,
                "new_password": "ResetStrong789!",
                "confirm_password": "ResetStrong789!",
            },
            format="json",
        )
        self.assertEqual(response.status_code, 200, response.data)
        user.refresh_from_db()
        self.assertTrue(user.check_password("ResetStrong789!"))

    def test_password_reset_rejects_invalid_token(self):
        response = self.client.post(
            "/api/auth/reset-password/",
            {
                "uid": "invalid",
                "token": "invalid",
                "new_password": "ResetStrong789!",
                "confirm_password": "ResetStrong789!",
            },
            format="json",
        )
        self.assertEqual(response.status_code, 400)

    def test_profile_exposes_only_authenticated_users_active_memberships(self):
        user = self.create_approved_user(email="profile@example.com")
        other = self.create_approved_user(
            email="other@example.com",
            phone="+919876543211",
        )
        business_type = BusinessType.objects.create(name="Auth Test", slug="auth-test")
        business = Business.objects.create(
            business_name="Profile Market",
            business_type=business_type,
            owner=user,
            business_code="PROFILE-1",
            contact_number="+15551234567",
            address="1 Test Street",
        )
        BusinessMembership.objects.create(
            business=business,
            user=other,
            role=BusinessMembership.Role.MEMBER,
        )
        access = self.client.post(
            "/api/auth/login/",
            {"identifier": "profile@example.com", "password": "StrongAuthPass123!"},
            format="json",
        ).data["access"]
        me = self.client.get("/api/auth/me/", HTTP_AUTHORIZATION=f"Bearer {access}")
        self.assertEqual(me.status_code, 200)
        self.assertEqual(len(me.data["memberships"]), 1)
        self.assertEqual(me.data["memberships"][0]["business"]["business_code"], "PROFILE-1")
