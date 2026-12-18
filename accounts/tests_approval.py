from django.test import TestCase
from rest_framework.test import APIClient

from accounts.models import (
    ShopkeeperAccountAction,
    ShopkeeperApplication,
    User,
)


class ShopkeeperApprovalAPITests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.admin = User.objects.create_superuser(
            "admin@example.com",
            "StrongAdminPass123!",
            first_name="Platform Admin",
        )
        self.pending_user = User.objects.create_user(
            email=None,
            password="StrongShopPass123!",
            first_name="Pending Owner",
            phone_number="+919876543210",
            account_status=User.AccountStatus.PENDING,
        )
        self.pending_application = ShopkeeperApplication.objects.create(
            user=self.pending_user
        )
        self.approved_user = User.objects.create_user(
            email=None,
            password="StrongShopPass123!",
            first_name="Approved Owner",
            phone_number="+919876543211",
            account_status=User.AccountStatus.APPROVED,
        )
        self.approved_application = ShopkeeperApplication.objects.create(
            user=self.approved_user,
            status=ShopkeeperApplication.Status.APPROVED,
            reviewed_by=self.admin,
        )
        self.rejected_user = User.objects.create_user(
            email=None,
            password="StrongShopPass123!",
            first_name="Rejected Owner",
            phone_number="+919876543212",
            account_status=User.AccountStatus.REJECTED,
        )
        self.rejected_application = ShopkeeperApplication.objects.create(
            user=self.rejected_user,
            status=ShopkeeperApplication.Status.REJECTED,
            reviewed_by=self.admin,
            rejection_reason="Incomplete registration details.",
        )

    def authenticate_as(self, user):
        self.client.force_authenticate(user=user)

    def test_end_to_end_shopkeeper_registration_approval_and_rejection_flow(self):
        admin_login = self.client.post(
            "/api/auth/login/",
            {
                "identifier": "admin@example.com",
                "password": "StrongAdminPass123!",
            },
            format="json",
        )
        self.assertEqual(admin_login.status_code, 200, admin_login.data)
        admin_client = APIClient()
        admin_client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {admin_login.data['access']}"
        )

        shopkeeper_client = APIClient()
        registration = shopkeeper_client.post(
            "/api/auth/register/",
            {
                "owner_name": "New Market Owner",
                "mobile_number": "9876543213",
                "password": "StrongShopPass123!",
                "confirm_password": "StrongShopPass123!",
            },
            format="json",
        )
        self.assertEqual(registration.status_code, 201, registration.data)
        self.assertEqual(registration.data["status"], "PENDING")
        application_id = registration.data["application_id"]

        pending_login = shopkeeper_client.post(
            "/api/auth/login/",
            {
                "identifier": "9876543213",
                "password": "StrongShopPass123!",
            },
            format="json",
        )
        self.assertEqual(pending_login.status_code, 403)
        self.assertNotIn("access", pending_login.data)

        approve = admin_client.post(
            f"/api/admin/applications/{application_id}/approve/",
            {},
            format="json",
        )
        self.assertEqual(approve.status_code, 200, approve.data)
        approved_login = shopkeeper_client.post(
            "/api/auth/login/",
            {
                "identifier": "9876543213",
                "password": "StrongShopPass123!",
            },
            format="json",
        )
        self.assertEqual(approved_login.status_code, 200, approved_login.data)

        second_registration = shopkeeper_client.post(
            "/api/auth/register/",
            {
                "owner_name": "Second Shop Owner",
                "mobile_number": "9876543214",
                "password": "StrongShopPass123!",
                "confirm_password": "StrongShopPass123!",
            },
            format="json",
        )
        self.assertEqual(second_registration.status_code, 201)
        rejected = admin_client.post(
            f"/api/admin/applications/{second_registration.data['application_id']}/reject/",
            {"reason": "Shop address could not be verified."},
            format="json",
        )
        self.assertEqual(rejected.status_code, 200, rejected.data)
        rejected_login = shopkeeper_client.post(
            "/api/auth/login/",
            {
                "identifier": "9876543214",
                "password": "StrongShopPass123!",
            },
            format="json",
        )
        self.assertEqual(rejected_login.status_code, 403)
        self.assertIn("rejected", rejected_login.data["detail"])

    def test_non_admin_cannot_access_admin_apis_or_decide_applications(self):
        self.authenticate_as(self.approved_user)
        paths = [
            "/api/admin/dashboard/",
            "/api/admin/applications/pending/",
            f"/api/admin/applications/{self.pending_application.pk}/",
        ]
        for path in paths:
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 403)

        approve = self.client.post(
            f"/api/admin/applications/{self.pending_application.pk}/approve/",
            {},
            format="json",
        )
        reject = self.client.post(
            f"/api/admin/applications/{self.pending_application.pk}/reject/",
            {"reason": "Not eligible."},
            format="json",
        )
        self.assertEqual(approve.status_code, 403)
        self.assertEqual(reject.status_code, 403)

    def test_anonymous_user_cannot_access_admin_apis(self):
        response = self.client.get("/api/admin/dashboard/")
        self.assertEqual(response.status_code, 401)

    def test_super_admin_cannot_use_shopkeeper_business_apis(self):
        self.authenticate_as(self.admin)
        response = self.client.get("/api/businesses/")
        self.assertEqual(response.status_code, 403)

    def test_admin_dashboard_returns_database_counts_and_recent_applications(self):
        self.authenticate_as(self.admin)
        response = self.client.get("/api/admin/dashboard/")
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["total_shopkeepers"], 3)
        self.assertEqual(response.data["pending_applications"], 1)
        self.assertEqual(response.data["approved_shopkeepers"], 1)
        self.assertEqual(response.data["rejected_applications"], 1)
        self.assertEqual(response.data["suspended_shopkeepers"], 0)
        self.assertEqual(len(response.data["recent_applications"]), 3)

    def test_admin_can_search_pending_applications_and_get_details(self):
        self.authenticate_as(self.admin)
        response = self.client.get(
            "/api/admin/applications/pending/?search=Pending%20Owner&page_size=5"
        )
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["count"], 1)
        item = response.data["results"][0]
        self.assertEqual(item["owner_name"], "Pending Owner")
        self.assertEqual(item["mobile_number"], "+919876543210")

        details = self.client.get(
            f"/api/admin/applications/{self.pending_application.pk}/"
        )
        self.assertEqual(details.status_code, 200, details.data)
        self.assertEqual(details.data["status"], "PENDING")

    def test_super_admin_approves_only_pending_applications_and_records_reviewer(self):
        self.authenticate_as(self.admin)
        response = self.client.post(
            f"/api/admin/applications/{self.pending_application.pk}/approve/",
            {},
            format="json",
        )
        self.assertEqual(response.status_code, 200, response.data)
        self.pending_user.refresh_from_db()
        self.pending_application.refresh_from_db()
        self.assertEqual(self.pending_user.account_status, User.AccountStatus.APPROVED)
        self.assertTrue(self.pending_user.is_active)
        self.assertEqual(
            self.pending_application.status,
            ShopkeeperApplication.Status.APPROVED,
        )
        self.assertEqual(self.pending_application.reviewed_by, self.admin)
        self.assertIsNotNone(self.pending_application.reviewed_at)

        duplicate = self.client.post(
            f"/api/admin/applications/{self.pending_application.pk}/approve/",
            {},
            format="json",
        )
        self.assertEqual(duplicate.status_code, 409)

    def test_super_admin_rejects_pending_application_with_reason(self):
        self.authenticate_as(self.admin)
        missing_reason = self.client.post(
            f"/api/admin/applications/{self.pending_application.pk}/reject/",
            {},
            format="json",
        )
        self.assertEqual(missing_reason.status_code, 400)

        response = self.client.post(
            f"/api/admin/applications/{self.pending_application.pk}/reject/",
            {
                "reason": "Please provide a valid shop address.",
                "admin_remarks": "Asked applicant to reapply with details.",
            },
            format="json",
        )
        self.assertEqual(response.status_code, 200, response.data)
        self.pending_user.refresh_from_db()
        self.pending_application.refresh_from_db()
        self.assertEqual(self.pending_user.account_status, User.AccountStatus.REJECTED)
        self.assertEqual(
            self.pending_application.rejection_reason,
            "Please provide a valid shop address.",
        )
        self.assertEqual(
            self.pending_application.admin_remarks,
            "Asked applicant to reapply with details.",
        )
        self.assertIsNotNone(self.pending_application.reviewed_at)

        duplicate = self.client.post(
            f"/api/admin/applications/{self.pending_application.pk}/reject/",
            {"reason": "Duplicate decision."},
            format="json",
        )
        self.assertEqual(duplicate.status_code, 409)

    def test_approved_and_rejected_lists_have_expected_data(self):
        self.authenticate_as(self.admin)
        approved = self.client.get("/api/admin/shopkeepers/approved/")
        rejected = self.client.get("/api/admin/applications/rejected/")
        self.assertEqual(approved.status_code, 200)
        self.assertEqual(approved.data["count"], 1)
        self.assertEqual(
            approved.data["results"][0]["mobile_number"],
            self.approved_user.phone_number,
        )
        self.assertEqual(rejected.status_code, 200)
        self.assertEqual(rejected.data["count"], 1)
        self.assertEqual(
            rejected.data["results"][0]["rejection_reason"],
            "Incomplete registration details.",
        )

    def test_pending_rejected_and_suspended_users_cannot_use_protected_apis(self):
        for user in (self.pending_user, self.rejected_user):
            with self.subTest(status=user.account_status):
                self.authenticate_as(user)
                response = self.client.get("/api/auth/me/")
                self.assertEqual(response.status_code, 403)
                businesses = self.client.get("/api/businesses/")
                self.assertEqual(businesses.status_code, 403)

        self.approved_user.account_status = User.AccountStatus.SUSPENDED
        self.approved_user.is_active = False
        self.approved_user.save(update_fields=["account_status", "is_active"])
        self.authenticate_as(self.approved_user)
        response = self.client.get("/api/businesses/")
        self.assertEqual(response.status_code, 403)

    def test_super_admin_can_suspend_and_reactivate_shopkeeper_with_audit(self):
        self.authenticate_as(self.admin)
        suspend = self.client.post(
            f"/api/admin/shopkeepers/{self.approved_user.pk}/suspend/",
            {"reason": "Temporary account review."},
            format="json",
        )
        self.assertEqual(suspend.status_code, 200, suspend.data)
        self.approved_user.refresh_from_db()
        self.assertEqual(
            self.approved_user.account_status,
            User.AccountStatus.SUSPENDED,
        )
        self.assertFalse(self.approved_user.is_active)
        self.assertEqual(
            ShopkeeperAccountAction.objects.get(user=self.approved_user).action,
            ShopkeeperAccountAction.Action.SUSPENDED,
        )

        suspended = self.client.get("/api/admin/shopkeepers/suspended/")
        self.assertEqual(suspended.status_code, 200)
        self.assertEqual(suspended.data["count"], 1)

        reactivate = self.client.post(
            f"/api/admin/shopkeepers/{self.approved_user.pk}/reactivate/",
            {},
            format="json",
        )
        self.assertEqual(reactivate.status_code, 200, reactivate.data)
        self.approved_user.refresh_from_db()
        self.assertEqual(
            self.approved_user.account_status,
            User.AccountStatus.APPROVED,
        )
        self.assertTrue(self.approved_user.is_active)
        self.assertEqual(
            ShopkeeperAccountAction.objects.filter(user=self.approved_user).count(),
            2,
        )

    def test_suspension_and_reactivation_do_not_revive_old_access_or_refresh_tokens(self):
        shopkeeper_client = APIClient()
        login = shopkeeper_client.post(
            "/api/auth/login/",
            {
                "identifier": self.approved_user.phone_number,
                "password": "StrongShopPass123!",
            },
            format="json",
        )
        self.assertEqual(login.status_code, 200, login.data)
        old_access = login.data["access"]
        old_refresh = shopkeeper_client.cookies["kirana_refresh"].value

        self.authenticate_as(self.admin)
        self.client.post(
            f"/api/admin/shopkeepers/{self.approved_user.pk}/suspend/",
            {},
            format="json",
        )
        old_access_response = shopkeeper_client.get(
            "/api/auth/me/",
            HTTP_AUTHORIZATION=f"Bearer {old_access}",
        )
        self.assertEqual(old_access_response.status_code, 401)

        self.client.post(
            f"/api/admin/shopkeepers/{self.approved_user.pk}/reactivate/",
            {},
            format="json",
        )
        stale_access_response = shopkeeper_client.get(
            "/api/auth/me/",
            HTTP_AUTHORIZATION=f"Bearer {old_access}",
        )
        stale_refresh_response = shopkeeper_client.post(
            "/api/auth/token/refresh/",
            {},
            format="json",
            HTTP_COOKIE=f"kirana_refresh={old_refresh}",
        )
        self.assertEqual(stale_access_response.status_code, 401)
        self.assertEqual(stale_refresh_response.status_code, 401)

    def test_shopkeeper_cannot_change_own_role_or_account_status(self):
        self.authenticate_as(self.approved_user)
        response = self.client.patch(
            "/api/auth/me/",
            {"is_superuser": True, "account_status": "APPROVED"},
            format="json",
        )
        self.assertEqual(response.status_code, 405)
        self.approved_user.refresh_from_db()
        self.assertFalse(self.approved_user.is_superuser)
