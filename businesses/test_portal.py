from urllib.parse import urlparse

from django.contrib.auth.hashers import check_password, make_password
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import RefreshToken

from accounts.models import User

from .models import (
    Business,
    BusinessType,
    Customer,
    CustomerPortalAccount,
    CustomerPortalInvitation,
    CustomerPortalLink,
)
from .portal_tokens import create_portal_tokens


class CustomerPortalTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = User.objects.create_user("portal-owner@example.com", "password-123")
        business_type = BusinessType.objects.create(name="Portal grocery", slug="portal-grocery")
        cls.business = Business.objects.create(
            business_name="Portal Market",
            business_type=business_type,
            owner=cls.owner,
            business_code="PORTAL-1",
            contact_number="+919876543210",
            address="1 Market Road",
        )
        cls.customer = Customer.objects.create(
            business=cls.business,
            name="Ravi Customer",
            mobile_number="+919876543210",
            created_by=cls.owner,
            updated_by=cls.owner,
        )

    def setUp(self):
        self.client = APIClient()

    @staticmethod
    def _portal_client(account):
        _, access, _ = create_portal_tokens(account)
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {access}")
        return client

    def _shopkeeper_client(self):
        client = APIClient()
        client.force_authenticate(self.owner)
        return client

    def _create_invitation(self, customer=None):
        customer = customer or self.customer
        response = self._shopkeeper_client().post(
            f"/api/businesses/{self.business.pk}/customers/{customer.pk}/portal-invitations/",
            {},
            format="json",
        )
        self.assertEqual(response.status_code, 201, response.data)
        token = urlparse(response.data["invitation_url"]).path.rsplit("/", 1)[-1]
        return response, token

    def test_qr_setup_creates_hashed_pin_and_isolated_portal_session(self):
        invitation_response, token = self._create_invitation()
        invitation = CustomerPortalInvitation.objects.get(pk=invitation_response.data["id"])
        self.assertEqual(invitation.purpose, CustomerPortalInvitation.Purpose.ACCESS)
        self.assertEqual(len(invitation.token_hash), 64)
        self.assertNotEqual(invitation.token_hash, token)
        self.assertLessEqual(
            (invitation.expires_at - invitation.created_at).total_seconds(),
            600,
        )
        self.assertEqual(CustomerPortalLink.objects.get(customer=self.customer).status, "PENDING")

        weak_pin = self.client.post(
            f"/api/customer-portal/invitations/{token}/setup/",
            {"pin": "123456", "confirm_pin": "123456"},
            format="json",
        )
        self.assertEqual(weak_pin.status_code, 400)
        self.assertFalse(CustomerPortalAccount.objects.filter(mobile_number="+919876543210").exists())

        details = self.client.get(f"/api/customer-portal/invitations/{token}/")
        self.assertEqual(details.status_code, 200, details.data)
        self.assertEqual(details.data["purpose"], CustomerPortalInvitation.Purpose.ACCESS)
        setup = self.client.post(
            f"/api/customer-portal/invitations/{token}/setup/",
            {"pin": "482731", "confirm_pin": "482731"},
            format="json",
        )
        self.assertEqual(setup.status_code, 200, setup.data)
        self.assertIn("kirana_customer_portal_refresh", setup.cookies)
        account = CustomerPortalAccount.objects.get(mobile_number="+919876543210")
        self.assertTrue(check_password("482731", account.pin_hash))
        self.assertNotEqual(account.pin_hash, "482731")
        self.assertEqual(
            CustomerPortalLink.objects.get(customer=self.customer).portal_account,
            account,
        )

        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {setup.data['access']}")
        self.assertEqual(self.client.get("/api/customer-portal/auth/me/").status_code, 200)
        self.assertEqual(self.client.get("/api/businesses/").status_code, 401)

        shopkeeper_token = str(RefreshToken.for_user(self.owner).access_token)
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {shopkeeper_token}")
        self.assertEqual(self.client.get("/api/customer-portal/auth/me/").status_code, 401)
        self.assertEqual(
            self.client.post(
                f"/api/customer-portal/invitations/{token}/setup/",
                {"pin": "482731", "confirm_pin": "482731"},
                format="json",
            ).status_code,
            410,
        )

    @override_settings(FRONTEND_URL="http://192.168.1.20:5173")
    def test_invitation_uses_the_configured_frontend_url_for_mobile_qr(self):
        response = self._shopkeeper_client().post(
            f"/api/businesses/{self.business.pk}/customers/{self.customer.pk}/portal-invitations/",
            {},
            format="json",
            HTTP_ORIGIN="http://localhost:5173",
        )
        self.assertEqual(response.status_code, 201, response.data)
        self.assertTrue(
            response.data["invitation_url"].startswith(
                "http://192.168.1.20:5173/customer/invitation/"
            )
        )

    def test_existing_account_must_authenticate_before_accepting_invitation(self):
        account = CustomerPortalAccount.objects.create(
            mobile_number="+919876543210",
            pin_hash=make_password("482731"),
        )
        wrong_account = CustomerPortalAccount.objects.create(
            mobile_number="+919876543211",
            pin_hash=make_password("583920"),
        )
        invitation_response, token = self._create_invitation()
        setup = self.client.post(
            f"/api/customer-portal/invitations/{token}/setup/",
            {"pin": "482731", "confirm_pin": "482731"},
            format="json",
        )
        self.assertEqual(setup.status_code, 409)
        self.assertEqual(setup.data["code"], "portal_account_exists")

        wrong_client = self._portal_client(wrong_account)
        self.assertEqual(
            wrong_client.post(
                f"/api/customer-portal/invitations/{token}/accept/",
                {},
                format="json",
            ).status_code,
            403,
        )
        invited_client = self._portal_client(account)
        accepted = invited_client.post(
            f"/api/customer-portal/invitations/{token}/accept/",
            {},
            format="json",
        )
        self.assertEqual(accepted.status_code, 200, accepted.data)
        self.assertEqual(CustomerPortalLink.objects.get(customer=self.customer).portal_account, account)
        self.assertEqual(
            CustomerPortalInvitation.objects.get(pk=invitation_response.data["id"]).status,
            CustomerPortalInvitation.Status.ACCEPTED,
        )
        self.assertEqual(
            wrong_client.get(
                f"/api/customer-portal/shops/{CustomerPortalLink.objects.get(customer=self.customer).pk}/"
            ).status_code,
            404,
        )

    @override_settings(
        CUSTOMER_PORTAL_PIN_MAX_MOBILE_ATTEMPTS=2,
        CUSTOMER_PORTAL_PIN_MAX_IP_ATTEMPTS=10,
    )
    def test_pin_login_throttles_incorrect_attempts_and_accepts_correct_pin(self):
        CustomerPortalAccount.objects.create(
            mobile_number="+919876543210",
            pin_hash=make_password("482731"),
        )
        login_path = "/api/customer-portal/auth/login/"
        wrong_payload = {"mobile_number": "9876543210", "pin": "111222"}
        self.assertEqual(self.client.post(login_path, wrong_payload, format="json").status_code, 401)
        self.assertEqual(self.client.post(login_path, wrong_payload, format="json").status_code, 401)
        self.assertEqual(self.client.post(login_path, wrong_payload, format="json").status_code, 429)

        correct = self.client.post(
            login_path,
            {"mobile_number": "9876543210", "pin": "482731"},
            format="json",
        )
        self.assertEqual(correct.status_code, 200, correct.data)
        self.assertIn("kirana_customer_portal_refresh", correct.cookies)

    def test_pin_reset_qr_is_one_time_and_revokes_existing_sessions(self):
        account = CustomerPortalAccount.objects.create(
            mobile_number="+919876543210",
            pin_hash=make_password("482731"),
        )
        link = CustomerPortalLink.objects.create(
            customer=self.customer,
            portal_account=account,
            status=CustomerPortalLink.Status.ACTIVE,
            linked_at=timezone.now(),
        )
        _, old_access, _ = create_portal_tokens(account)
        shopkeeper = self._shopkeeper_client()
        reset_response = shopkeeper.post(
            f"/api/businesses/{self.business.pk}/customers/{self.customer.pk}/portal-pin-reset/",
            {},
            format="json",
        )
        self.assertEqual(reset_response.status_code, 201, reset_response.data)
        self.assertEqual(reset_response.data["purpose"], CustomerPortalInvitation.Purpose.PIN_RESET)
        token = urlparse(reset_response.data["invitation_url"]).path.rsplit("/", 1)[-1]

        reset = self.client.post(
            f"/api/customer-portal/invitations/{token}/reset-pin/",
            {"pin": "593827", "confirm_pin": "593827"},
            format="json",
        )
        self.assertEqual(reset.status_code, 200, reset.data)
        account.refresh_from_db()
        self.assertTrue(check_password("593827", account.pin_hash))
        self.assertEqual(
            self.client.post(
                f"/api/customer-portal/invitations/{token}/reset-pin/",
                {"pin": "593827", "confirm_pin": "593827"},
                format="json",
            ).status_code,
            410,
        )
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {old_access}")
        self.assertEqual(self.client.get("/api/customer-portal/auth/me/").status_code, 401)
        self.client.credentials()
        self.assertEqual(
            self.client.post(
                "/api/customer-portal/auth/login/",
                {"mobile_number": "9876543210", "pin": "482731"},
                format="json",
            ).status_code,
            401,
        )
        self.assertEqual(
            self.client.post(
                "/api/customer-portal/auth/login/",
                {"mobile_number": "9876543210", "pin": "593827"},
                format="json",
            ).status_code,
            200,
        )
        link.refresh_from_db()
        self.assertEqual(link.status, CustomerPortalLink.Status.ACTIVE)

    def test_duplicate_invitation_does_not_return_the_raw_token_and_expiry_is_enforced(self):
        shopkeeper = self._shopkeeper_client()
        path = f"/api/businesses/{self.business.pk}/customers/{self.customer.pk}/portal-invitations/"
        first = shopkeeper.post(path, {}, format="json")
        duplicate = shopkeeper.post(path, {}, format="json")
        self.assertEqual(first.status_code, 201)
        self.assertEqual(duplicate.status_code, 200)
        self.assertNotIn("invitation_url", duplicate.data)

        token = urlparse(first.data["invitation_url"]).path.rsplit("/", 1)[-1]
        invitation = CustomerPortalInvitation.objects.get(pk=first.data["id"])
        invitation.expires_at = timezone.now()
        invitation.save(update_fields=["expires_at"])
        self.assertEqual(self.client.get(f"/api/customer-portal/invitations/{token}/").status_code, 410)

    def test_revoke_access_invalidates_link_and_pending_pin_reset_qr(self):
        account = CustomerPortalAccount.objects.create(
            mobile_number="+919876543210",
            pin_hash=make_password("482731"),
        )
        link = CustomerPortalLink.objects.create(
            customer=self.customer,
            portal_account=account,
            status=CustomerPortalLink.Status.ACTIVE,
            linked_at=timezone.now(),
        )
        reset_response = self._shopkeeper_client().post(
            f"/api/businesses/{self.business.pk}/customers/{self.customer.pk}/portal-pin-reset/",
            {},
            format="json",
        )
        self.assertEqual(reset_response.status_code, 201)
        token = urlparse(reset_response.data["invitation_url"]).path.rsplit("/", 1)[-1]

        revoked = self._shopkeeper_client().post(
            f"/api/businesses/{self.business.pk}/customers/{self.customer.pk}/portal-access/revoke/",
            {},
            format="json",
        )
        self.assertEqual(revoked.status_code, 200, revoked.data)
        self.assertEqual(
            CustomerPortalInvitation.objects.get(purpose=CustomerPortalInvitation.Purpose.PIN_RESET).status,
            CustomerPortalInvitation.Status.REVOKED,
        )
        self.assertEqual(self.client.get(f"/api/customer-portal/invitations/{token}/").status_code, 410)
        client = self._portal_client(account)
        self.assertEqual(client.get(f"/api/customer-portal/shops/{link.pk}/").status_code, 404)
