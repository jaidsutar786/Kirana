from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest import skipIf
import uuid

from django.core.exceptions import ValidationError
from django.db import IntegrityError, close_old_connections, connection, connections, transaction

from django.test import TestCase, TransactionTestCase
from rest_framework.test import APIClient

from branches.models import BusinessBranch
from accounts.models import ShopkeeperApplication, User

from .models import (
    Business,
    BusinessMembership,
    BusinessSettings,
    BusinessType,
    Customer,
    KhataEntry,
    Payment,
)


class BusinessDomainTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = User.objects.create_user("owner@example.com", "password-123")
        cls.member = User.objects.create_user("member@example.com", "password-123")
        cls.other_owner = User.objects.create_user("other@example.com", "password-123")
        cls.business_type, _ = BusinessType.objects.get_or_create(
            slug="grocery",
            defaults={"name": "Grocery"},
        )

    def make_business(self, owner=None, code="GROCERY-1"):
        return Business.objects.create(
            business_name="Corner Market",
            business_type=self.business_type,
            owner=owner or self.owner,
            business_code=code,
            contact_number="+1 555 123 4567",
            email="shop@example.com",
            address="123 Main Street",
        )

    def test_business_creation_adds_owner_membership_and_default_settings(self):
        business = self.make_business()

        membership = BusinessMembership.objects.get(business=business, user=self.owner)
        settings = BusinessSettings.objects.get(business=business)
        self.assertEqual(membership.role, BusinessMembership.Role.OWNER)
        self.assertTrue(membership.is_active)
        self.assertEqual(settings.currency, "USD")

    def test_user_can_belong_to_multiple_businesses(self):
        first = self.make_business(code="MARKET-1")
        second = self.make_business(code="MARKET-2")
        BusinessMembership.objects.create(
            business=first,
            user=self.member,
            role=BusinessMembership.Role.MEMBER,
        )
        BusinessMembership.objects.create(
            business=second,
            user=self.member,
            role=BusinessMembership.Role.MANAGER,
        )

        self.assertEqual(self.member.business_memberships.count(), 2)

    def test_business_can_have_multiple_branches(self):
        business = self.make_business()
        BusinessBranch.objects.create(
            business=business,
            branch_name="Downtown",
            branch_code="DT",
            address="1 Market Street",
            contact_number="+1 555 111 2222",
        )
        BusinessBranch.objects.create(
            business=business,
            branch_name="Uptown",
            branch_code="UT",
            address="2 Market Street",
            contact_number="+1 555 333 4444",
        )

        self.assertEqual(business.branches.count(), 2)

    def test_duplicate_membership_is_rejected_by_database_constraint(self):
        business = self.make_business()
        BusinessMembership.objects.create(
            business=business,
            user=self.member,
            role=BusinessMembership.Role.MEMBER,
        )

        with self.assertRaises(ValidationError):
            BusinessMembership.objects.create(
                business=business,
                user=self.member,
                role=BusinessMembership.Role.ADMIN,
            )

    def test_owner_membership_cannot_be_demoted_or_deactivated(self):
        business = self.make_business()
        owner_membership = BusinessMembership.objects.get(
            business=business,
            user=self.owner,
        )
        owner_membership.role = BusinessMembership.Role.ADMIN

        with self.assertRaises(ValidationError):
            owner_membership.save()

        owner_membership.refresh_from_db()
        owner_membership.is_active = False
        with self.assertRaises(ValidationError):
            owner_membership.save()

    def test_duplicate_branch_code_is_rejected_within_business(self):
        business = self.make_business()
        BusinessBranch.objects.create(
            business=business,
            branch_name="Downtown",
            branch_code="DT",
            address="1 Market Street",
            contact_number="+1 555 111 2222",
        )

        with self.assertRaises(IntegrityError), transaction.atomic():
            BusinessBranch.objects.create(
                business=business,
                branch_name="Downtown 2",
                branch_code="dt",
                address="2 Market Street",
                contact_number="+1 555 333 4444",
            )

    def test_changing_owner_keeps_owner_membership_consistent(self):
        business = self.make_business()
        business.owner = self.other_owner
        business.save()

        self.assertEqual(
            BusinessMembership.objects.get(business=business, user=self.owner).role,
            BusinessMembership.Role.ADMIN,
        )
        self.assertEqual(
            BusinessMembership.objects.get(business=business, user=self.other_owner).role,
            BusinessMembership.Role.OWNER,
        )


class BusinessAPITests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = User.objects.create_user("owner@example.com", "password-123")
        cls.member = User.objects.create_user("member@example.com", "password-123")
        cls.stranger = User.objects.create_user("stranger@example.com", "password-123")
        cls.business_type, _ = BusinessType.objects.get_or_create(
            slug="grocery",
            defaults={"name": "Grocery"},
        )
        cls.inactive_type, _ = BusinessType.objects.get_or_create(
            slug="inactive-test",
            defaults={"name": "Inactive test", "is_active": False},
        )
        cls.business = Business.objects.create(
            business_name="Owner Market",
            business_type=cls.business_type,
            owner=cls.owner,
            business_code="OWNER-1",
            contact_number="+1 555 123 4567",
            address="123 Main Street",
        )
        BusinessMembership.objects.create(
            business=cls.business,
            user=cls.member,
            role=BusinessMembership.Role.MEMBER,
        )
        cls.branch = BusinessBranch.objects.create(
            business=cls.business,
            branch_name="Main",
            branch_code="MAIN",
            address="123 Main Street",
            contact_number="+1 555 123 4567",
        )
        cls.other_business = Business.objects.create(
            business_name="Other Market",
            business_type=cls.business_type,
            owner=cls.stranger,
            business_code="OTHER-1",
            contact_number="+1 555 987 6543",
            address="987 Side Street",
        )

    def setUp(self):
        self.client = APIClient()

    def test_business_types_are_public_and_inactive_types_are_hidden(self):
        response = self.client.get("/api/business-types/")

        self.assertEqual(response.status_code, 200)
        slugs = [item["slug"] for item in response.data]
        self.assertIn("grocery", slugs)
        self.assertNotIn("inactive-test", slugs)

    def test_business_endpoints_require_authentication(self):
        for path in [
            "/api/businesses/",
            f"/api/businesses/{self.business.pk}/",
            f"/api/businesses/{self.business.pk}/branches/",
        ]:
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 401)

        response = self.client.post(
            "/api/businesses/",
            {"business_name": "No Auth", "business_type_id": str(self.business_type.pk)},
            format="json",
        )
        self.assertEqual(response.status_code, 401)

    def test_create_business_sets_request_user_as_owner(self):
        self.client.force_authenticate(self.owner)
        response = self.client.post(
            "/api/businesses/",
            {
                "business_name": "New Market",
                "business_type_id": str(self.business_type.pk),
                "business_code": "new-1",
                "contact_number": "+1 555 123 4567",
                "email": "new@example.com",
                "address": "456 New Street",
            },
            format="json",
        )

        self.assertEqual(response.status_code, 201, response.data)
        created = Business.objects.get(pk=response.data["id"])
        self.assertEqual(created.owner, self.owner)
        self.assertEqual(created.business_code, "NEW-1")
        self.assertTrue(
            BusinessMembership.objects.filter(
                business=created,
                user=self.owner,
                role=BusinessMembership.Role.OWNER,
            ).exists()
        )

    def test_inactive_business_type_cannot_be_used(self):
        self.client.force_authenticate(self.owner)
        response = self.client.post(
            "/api/businesses/",
            {
                "business_name": "Invalid Type Market",
                "business_type_id": str(self.inactive_type.pk),
                "business_code": "INVALID-1",
                "contact_number": "+1 555 123 4567",
                "address": "456 New Street",
            },
            format="json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn("business_type_id", response.data)

    def test_duplicate_business_code_returns_validation_error(self):
        self.client.force_authenticate(self.owner)
        response = self.client.post(
            "/api/businesses/",
            {
                "business_name": "Duplicate Market",
                "business_type_id": str(self.business_type.pk),
                "business_code": "owner-1",
                "contact_number": "+1 555 123 4567",
                "address": "456 New Street",
            },
            format="json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn("business_code", response.data)

    def test_list_and_details_are_scoped_to_active_memberships(self):
        self.client.force_authenticate(self.member)

        list_response = self.client.get("/api/businesses/")
        detail_response = self.client.get(f"/api/businesses/{self.business.pk}/")
        other_response = self.client.get(f"/api/businesses/{self.other_business.pk}/")

        self.assertEqual(list_response.status_code, 200)
        self.assertEqual([item["id"] for item in list_response.data], [str(self.business.pk)])
        self.assertEqual(detail_response.status_code, 200)
        self.assertEqual(other_response.status_code, 404)

    def test_branch_list_is_scoped_and_cross_business_access_is_hidden(self):
        self.client.force_authenticate(self.member)

        own_response = self.client.get(f"/api/businesses/{self.business.pk}/branches/")
        other_response = self.client.get(
            f"/api/businesses/{self.other_business.pk}/branches/"
        )

        self.assertEqual(own_response.status_code, 200)
        self.assertEqual([item["id"] for item in own_response.data], [str(self.branch.pk)])
        self.assertEqual(other_response.status_code, 404)

    def test_member_can_read_but_cannot_patch_business(self):
        self.client.force_authenticate(self.member)
        response = self.client.patch(
            f"/api/businesses/{self.business.pk}/",
            {"business_name": "Unauthorized Rename"},
            format="json",
        )

        self.assertEqual(response.status_code, 403)
        self.business.refresh_from_db()
        self.assertEqual(self.business.business_name, "Owner Market")

    def test_inactive_membership_does_not_grant_tenant_access(self):
        BusinessMembership.objects.filter(
            business=self.business,
            user=self.member,
        ).update(is_active=False)
        self.client.force_authenticate(self.member)

        list_response = self.client.get("/api/businesses/")
        detail_response = self.client.get(f"/api/businesses/{self.business.pk}/")
        branch_response = self.client.get(
            f"/api/businesses/{self.business.pk}/branches/"
        )

        self.assertEqual(list_response.data, [])
        self.assertEqual(detail_response.status_code, 404)
        self.assertEqual(branch_response.status_code, 404)

    def test_owner_can_patch_business(self):
        self.client.force_authenticate(self.owner)
        response = self.client.patch(
            f"/api/businesses/{self.business.pk}/",
            {"business_name": "Renamed Market"},
            format="json",
        )

        self.assertEqual(response.status_code, 200, response.data)
        self.business.refresh_from_db()
        self.assertEqual(self.business.business_name, "Renamed Market")


class CustomerAPITests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = User.objects.create_user("customer-owner@example.com", "password-123")
        cls.other_owner = User.objects.create_user("other-owner@example.com", "password-123")
        cls.member = User.objects.create_user("customer-member@example.com", "password-123")
        cls.business_type, _ = BusinessType.objects.get_or_create(
            slug="customer-test-grocery",
            defaults={"name": "Customer Test Grocery"},
        )
        cls.business = Business.objects.create(
            business_name="Customer Test Shop A",
            business_type=cls.business_type,
            owner=cls.owner,
            business_code="CUSTOMER-SHOP-A",
            contact_number="+919876543210",
            address="Main Road",
        )
        cls.other_business = Business.objects.create(
            business_name="Customer Test Shop B",
            business_type=cls.business_type,
            owner=cls.other_owner,
            business_code="CUSTOMER-SHOP-B",
            contact_number="+919876543211",
            address="Market Road",
        )
        cls.member_membership = BusinessMembership.objects.create(
            business=cls.business,
            user=cls.member,
            role=BusinessMembership.Role.MEMBER,
        )

    def setUp(self):
        self.client = APIClient()
        self.list_url = f"/api/businesses/{self.business.pk}/customers/"

    def create_customer(self, business=None, user=None, **values):
        return Customer.objects.create(
            business=business or self.business,
            name=values.pop("name", "Rahul Patil"),
            mobile_number=values.pop("mobile_number", "+919876543213"),
            created_by=user or self.owner,
            updated_by=user or self.owner,
            **values,
        )

    def test_create_normalizes_customer_and_sets_business_and_audit_users(self):
        self.client.force_authenticate(self.owner)
        response = self.client.post(
            self.list_url,
            {
                "name": "  Rahul Patil  ",
                "mobile_number": "09876543213",
                "village": "  Wagholi  ",
                "created_by_id": str(self.other_owner.pk),
            },
            format="json",
        )

        self.assertEqual(response.status_code, 201, response.data)
        customer = Customer.objects.get(pk=response.data["id"])
        self.assertEqual(customer.name, "Rahul Patil")
        self.assertEqual(customer.mobile_number, "+919876543213")
        self.assertEqual(customer.village, "Wagholi")
        self.assertEqual(customer.business, self.business)
        self.assertEqual(customer.created_by, self.owner)
        self.assertEqual(customer.updated_by, self.owner)

    def test_customer_name_is_required_and_mobile_is_optional(self):
        self.client.force_authenticate(self.owner)
        missing_name = self.client.post(
            self.list_url,
            {"mobile_number": ""},
            format="json",
        )
        optional_mobile = self.client.post(
            self.list_url,
            {"name": "  Walk-in Customer  ", "mobile_number": ""},
            format="json",
        )

        self.assertEqual(missing_name.status_code, 400)
        self.assertIn("name", missing_name.data)
        self.assertEqual(optional_mobile.status_code, 201, optional_mobile.data)
        self.assertEqual(optional_mobile.data["mobile_number"], "")
        self.assertEqual(optional_mobile.data["name"], "Walk-in Customer")

    def test_invalid_mobile_number_is_rejected(self):
        self.client.force_authenticate(self.owner)
        response = self.client.post(
            self.list_url,
            {"name": "Invalid Number", "mobile_number": "12345"},
            format="json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn("mobile_number", response.data)

    def test_existing_mobile_requires_explicit_duplicate_confirmation(self):
        self.create_customer()
        self.client.force_authenticate(self.owner)
        payload = {"name": "Rahul's Relative", "mobile_number": "9876543213"}

        warning = self.client.post(self.list_url, payload, format="json")
        confirmed = self.client.post(
            self.list_url,
            {**payload, "confirm_duplicate": True},
            format="json",
        )

        self.assertEqual(warning.status_code, 409)
        self.assertEqual(warning.data["code"], "duplicate_mobile")
        self.assertEqual(warning.data["duplicates"][0]["name"], "Rahul Patil")
        self.assertEqual(confirmed.status_code, 201, confirmed.data)
        self.assertEqual(
            Customer.objects.filter(
                business=self.business,
                mobile_number="+919876543213",
            ).count(),
            2,
        )

    def test_updating_to_an_existing_mobile_requires_confirmation(self):
        first = self.create_customer(name="First Customer", mobile_number="+919876543213")
        second = self.create_customer(name="Second Customer", mobile_number="+919876543214")
        self.client.force_authenticate(self.owner)
        url = f"{self.list_url}{second.pk}/"

        warning = self.client.patch(
            url,
            {"mobile_number": "9876543213"},
            format="json",
        )
        confirmed = self.client.patch(
            url,
            {"mobile_number": "9876543213", "confirm_duplicate": True},
            format="json",
        )

        self.assertEqual(warning.status_code, 409)
        self.assertEqual(warning.data["code"], "duplicate_mobile")
        self.assertEqual(confirmed.status_code, 200, confirmed.data)
        second.refresh_from_db()
        self.assertEqual(second.mobile_number, first.mobile_number)

    def test_list_search_pagination_and_archive_filter_are_business_scoped(self):
        first = self.create_customer(name="Rahul Patil", mobile_number="+919876543213")
        self.create_customer(name="Priya Shah", mobile_number="+919876543214")
        other_customer = self.create_customer(
            business=self.other_business,
            user=self.other_owner,
            name="Other Shop Customer",
            mobile_number="+919876543215",
        )
        other_customer.is_active = False
        other_customer.save(update_fields=["is_active", "updated_at"])
        first.is_active = False
        first.save(update_fields=["is_active", "updated_at"])
        self.client.force_authenticate(self.owner)

        by_name = self.client.get(f"{self.list_url}?search=Priya")
        by_mobile = self.client.get(f"{self.list_url}?search=9876543214")
        paginated = self.client.get(f"{self.list_url}?page_size=1")
        archived = self.client.get(f"{self.list_url}?status=archived")

        self.assertEqual(by_name.data["count"], 1)
        self.assertEqual(by_name.data["results"][0]["name"], "Priya Shah")
        self.assertEqual(by_mobile.data["count"], 1)
        self.assertEqual(by_mobile.data["results"][0]["name"], "Priya Shah")
        self.assertEqual(paginated.data["count"], 1)
        self.assertEqual(paginated.data["results"][0]["name"], "Priya Shah")
        self.assertEqual(archived.data["count"], 1)
        self.assertEqual(archived.data["results"][0]["id"], str(first.pk))

    def test_customer_detail_update_and_business_id_cannot_be_changed(self):
        customer = self.create_customer()
        self.client.force_authenticate(self.owner)

        detail = self.client.get(f"{self.list_url}{customer.pk}/")
        update = self.client.patch(
            f"{self.list_url}{customer.pk}/",
            {
                "name": "  Updated Name ",
                "address": "New address",
                "business_id": str(self.other_business.pk),
                "created_by_id": str(self.other_owner.pk),
            },
            format="json",
        )

        self.assertEqual(detail.status_code, 200)
        self.assertEqual(detail.data["business_id"], str(self.business.pk))
        self.assertEqual(update.status_code, 200, update.data)
        customer.refresh_from_db()
        self.assertEqual(customer.name, "Updated Name")
        self.assertEqual(customer.address, "New address")
        self.assertEqual(customer.business, self.business)
        self.assertEqual(customer.created_by, self.owner)
        self.assertEqual(customer.updated_by, self.owner)

    def test_customer_archive_restore_preserves_record_and_updates_summary(self):
        customer = self.create_customer()
        self.client.force_authenticate(self.owner)
        archive_url = f"{self.list_url}{customer.pk}/archive/"
        restore_url = f"{self.list_url}{customer.pk}/restore/"

        archived = self.client.post(archive_url, {}, format="json")
        active_list = self.client.get(self.list_url)
        archived_list = self.client.get(f"{self.list_url}?status=archived")
        archived_summary = self.client.get(
            f"/api/businesses/{self.business.pk}/customers/summary/"
        )

        self.assertEqual(archived.status_code, 200)
        customer.refresh_from_db()
        self.assertFalse(customer.is_active)
        self.assertIsNotNone(customer.archived_at)
        self.assertTrue(Customer.objects.filter(pk=customer.pk).exists())
        self.assertEqual(active_list.data["count"], 0)
        self.assertEqual(archived_list.data["count"], 1)
        self.assertEqual(archived_summary.data["total_active_customers"], 0)
        self.assertEqual(archived_summary.data["total_archived_customers"], 1)
        self.assertEqual(archived_summary.data["customers_added_today"], 1)

        restored = self.client.post(restore_url, {}, format="json")
        active_after_restore = self.client.get(self.list_url)
        self.assertEqual(restored.status_code, 200)
        customer.refresh_from_db()
        self.assertTrue(customer.is_active)
        self.assertIsNone(customer.archived_at)
        self.assertEqual(active_after_restore.data["count"], 1)

    def test_customer_apis_require_an_approved_shopkeeper(self):
        pending = User.objects.create_user(
            email=None,
            password="password-123",
            phone_number="+919876543216",
            account_status=User.AccountStatus.PENDING,
        )
        rejected = User.objects.create_user(
            email=None,
            password="password-123",
            phone_number="+919876543217",
            account_status=User.AccountStatus.REJECTED,
        )
        suspended = User.objects.create_user(
            email=None,
            password="password-123",
            phone_number="+919876543218",
            account_status=User.AccountStatus.SUSPENDED,
        )
        super_admin = User.objects.create_superuser(
            "customer-admin@example.com",
            "StrongAdminPass123!",
        )

        anonymous = self.client.get(self.list_url)
        self.assertEqual(anonymous.status_code, 401)
        for user in [pending, rejected, suspended, super_admin]:
            with self.subTest(status=user.account_status, is_superuser=user.is_superuser):
                self.client.force_authenticate(user)
                response = self.client.get(self.list_url)
                self.assertEqual(response.status_code, 403)

    def test_inactive_membership_and_other_business_ids_return_not_found(self):
        self.create_customer()
        self.client.force_authenticate(self.owner)
        other_business_response = self.client.get(
            f"/api/businesses/{self.other_business.pk}/customers/"
        )
        other_customer_response = self.client.get(
            f"/api/businesses/{self.business.pk}/customers/"
            f"{Customer.objects.filter(business=self.business).first().pk}/"
        )
        self.assertEqual(other_business_response.status_code, 404)
        self.assertEqual(other_customer_response.status_code, 200)

        self.client.force_authenticate(self.member)
        self.member_membership.is_active = False
        self.member_membership.save(update_fields=["is_active"])
        inactive_membership = self.client.get(
            f"/api/businesses/{self.business.pk}/customers/"
        )
        self.assertEqual(inactive_membership.status_code, 404)

    def test_customer_details_are_not_accessible_from_another_business(self):
        customer = self.create_customer()
        self.client.force_authenticate(self.other_owner)
        response = self.client.get(
            f"/api/businesses/{self.other_business.pk}/customers/{customer.pk}/"
        )
        self.assertEqual(response.status_code, 404)


class CustomerRegistrationIntegrationTests(TestCase):
    def test_new_shopkeeper_can_register_get_approved_create_business_and_add_customer(self):
        admin = User.objects.create_superuser(
            "phase2-admin@example.com",
            "StrongAdminPass123!",
        )
        admin_client = APIClient()
        admin_client.force_authenticate(admin)
        shopkeeper_client = APIClient()
        registration = shopkeeper_client.post(
            "/api/auth/register/",
            {
                "owner_name": "Phase Two Shopkeeper",
                "mobile_number": "9876543299",
                "password": "StrongShopPass123!",
                "confirm_password": "StrongShopPass123!",
            },
            format="json",
        )
        self.assertEqual(registration.status_code, 201, registration.data)
        self.assertEqual(registration.data["status"], "PENDING")

        pending_login = shopkeeper_client.post(
            "/api/auth/login/",
            {
                "identifier": "9876543299",
                "password": "StrongShopPass123!",
            },
            format="json",
        )
        self.assertEqual(pending_login.status_code, 403)
        approval = admin_client.post(
            f"/api/admin/applications/{registration.data['application_id']}/approve/",
            {},
            format="json",
        )
        self.assertEqual(approval.status_code, 200, approval.data)

        approved_login = shopkeeper_client.post(
            "/api/auth/login/",
            {
                "identifier": "9876543299",
                "password": "StrongShopPass123!",
            },
            format="json",
        )
        self.assertEqual(approved_login.status_code, 200, approved_login.data)
        shopkeeper_client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {approved_login.data['access']}"
        )
        business_type = BusinessType.objects.get(slug="grocery")
        business_response = shopkeeper_client.post(
            "/api/businesses/",
            {
                "business_name": "Phase Two Test Kirana",
                "business_type_id": str(business_type.pk),
                "business_code": "PHASE-TWO-TEST",
                "contact_number": "+919876543220",
                "address": "Test Market Road",
            },
            format="json",
        )
        self.assertEqual(business_response.status_code, 201, business_response.data)

        customer_response = shopkeeper_client.post(
            f"/api/businesses/{business_response.data['id']}/customers/",
            {
                "name": "Rahul Patil",
                "mobile_number": "9876543210",
                "village": "Wagholi",
            },
            format="json",
        )
        self.assertEqual(customer_response.status_code, 201, customer_response.data)
        self.assertEqual(customer_response.data["name"], "Rahul Patil")
        self.assertEqual(customer_response.data["business_id"], business_response.data["id"])
        self.assertEqual(
            shopkeeper_client.get(
                f"/api/businesses/{business_response.data['id']}/customers/"
            ).data["count"],
            1,
        )


@skipIf(connection.vendor != "postgresql", "PostgreSQL row-level locking is required.")
class CustomerDuplicateConcurrencyTests(TransactionTestCase):
    reset_sequences = True

    def setUp(self):
        self.owner = User.objects.create_user(
            email=None,
            password="StrongConcurrencyPass123!",
            phone_number=f"+919{uuid.uuid4().int % 1_000_000_000:09d}",
        )
        business_type, _ = BusinessType.objects.get_or_create(
            slug="customer-concurrency-test",
            defaults={"name": "Customer Concurrency Test"},
        )
        self.business = Business.objects.create(
            business_name="Customer Concurrency Test Shop",
            business_type=business_type,
            owner=self.owner,
            business_code=f"CONCURRENCY-{uuid.uuid4().hex[:12]}",
            contact_number="+919876543210",
            address="Test Road",
        )
        self.mobile_number = f"9{uuid.uuid4().int % 1_000_000_000:09d}"

    def test_concurrent_unconfirmed_duplicates_return_one_warning(self):
        start_requests = Barrier(2)
        url = f"/api/businesses/{self.business.pk}/customers/"

        def create_duplicate():
            close_old_connections()
            try:
                client = APIClient(HTTP_HOST="localhost")
                client.force_authenticate(self.owner)
                start_requests.wait(timeout=10)
                response = client.post(
                    url,
                    {
                        "name": f"Concurrent Customer {uuid.uuid4().hex[:8]}",
                        "mobile_number": self.mobile_number,
                    },
                    format="json",
                )
                return response.status_code
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as executor:
            statuses = sorted(executor.map(lambda _: create_duplicate(), range(2)))

        self.assertEqual(statuses, [201, 409])
        self.assertEqual(
            Customer.objects.filter(
                business=self.business,
                mobile_number=f"+91{self.mobile_number}",
            ).count(),
            1,
        )


class KhataAPITests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = User.objects.create_user(
            email="khata-owner@example.com",
            password="StrongKhataPass123!",
        )
        cls.other_owner = User.objects.create_user(
            email="khata-other-owner@example.com",
            password="StrongKhataPass123!",
        )
        cls.business_type, _ = BusinessType.objects.get_or_create(
            slug="khata-test-grocery",
            defaults={"name": "Khata Test Grocery"},
        )
        cls.business = Business.objects.create(
            business_name="Khata Test Shop A",
            business_type=cls.business_type,
            owner=cls.owner,
            business_code="KHATA-SHOP-A",
            contact_number="+919876543220",
            address="Khata Road",
        )
        cls.other_business = Business.objects.create(
            business_name="Khata Test Shop B",
            business_type=cls.business_type,
            owner=cls.other_owner,
            business_code="KHATA-SHOP-B",
            contact_number="+919876543221",
            address="Other Road",
        )
        cls.customer = Customer.objects.create(
            business=cls.business,
            name="Asha Khata",
            mobile_number="+919876543222",
            created_by=cls.owner,
            updated_by=cls.owner,
        )
        cls.other_customer = Customer.objects.create(
            business=cls.other_business,
            name="Other Customer",
            mobile_number="+919876543223",
            created_by=cls.other_owner,
            updated_by=cls.other_owner,
        )

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(self.owner)
        self.url = f"/api/businesses/{self.business.pk}/khata/entries/"

    def test_create_quick_amount_entry(self):
        response = self.client.post(
            self.url,
            {
                "customer_id": str(self.customer.pk),
                "entry_date": "2026-12-14",
                "entry_mode": "QUICK_AMOUNT",
                "total_amount": "150.00",
                "description": "Daily grocery",
            },
            format="json",
        )
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(str(response.data["total_amount"]), "150.00")
        self.assertEqual(response.data["items"], [])
        self.assertEqual(response.data["status"], "POSTED")

    def test_create_item_wise_entry_calculates_server_total(self):
        response = self.client.post(
            self.url,
            {
                "customer_id": str(self.customer.pk),
                "entry_date": "2026-12-14",
                "entry_mode": "ITEM_WISE",
                "total_amount": "1.00",
                "items": [
                    {"item_name": "Rice", "quantity": "2", "unit": "kg", "unit_price": "60"},
                    {"item_name": "Sugar", "quantity": "1", "unit": "kg", "unit_price": "45"},
                    {"item_name": "Oil", "quantity": "1", "unit": "litre", "unit_price": "150"},
                ],
            },
            format="json",
        )
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(str(response.data["total_amount"]), "315.00")
        self.assertEqual(str(response.data["items"][0]["line_total"]), "120.00")

    def test_reject_zero_negative_and_invalid_item_values(self):
        cases = [
            {"customer_id": str(self.customer.pk), "entry_mode": "QUICK_AMOUNT", "total_amount": "0"},
            {"customer_id": str(self.customer.pk), "entry_mode": "QUICK_AMOUNT", "total_amount": "-5"},
            {
                "customer_id": str(self.customer.pk),
                "entry_mode": "ITEM_WISE",
                "items": [{"item_name": "Rice", "quantity": "-1", "unit": "kg", "unit_price": "60"}],
            },
            {
                "customer_id": str(self.customer.pk),
                "entry_mode": "ITEM_WISE",
                "items": [{"item_name": "Rice", "quantity": "1", "unit": "kg", "unit_price": "-1"}],
            },
        ]
        for payload in cases:
            payload["entry_date"] = "2026-12-14"
            response = self.client.post(self.url, payload, format="json")
            self.assertIn(response.status_code, (400, 409))

    def test_cross_business_customer_is_rejected(self):
        response = self.client.post(
            self.url,
            {
                "customer_id": str(self.other_customer.pk),
                "entry_date": "2026-12-14",
                "entry_mode": "QUICK_AMOUNT",
                "total_amount": "100",
            },
            format="json",
        )
        self.assertEqual(response.status_code, 400)

    def test_archived_customer_cannot_receive_entry(self):
        self.customer.is_active = False
        self.customer.save(update_fields=["is_active", "updated_at"])
        response = self.client.post(
            self.url,
            {
                "customer_id": str(self.customer.pk),
                "entry_date": "2026-12-14",
                "entry_mode": "QUICK_AMOUNT",
                "total_amount": "100",
            },
            format="json",
        )
        self.assertEqual(response.status_code, 400)

    def test_history_filters_and_reversal_summary(self):
        quick = self.client.post(
            self.url,
            {
                "customer_id": str(self.customer.pk),
                "entry_date": "2026-12-14",
                "entry_mode": "QUICK_AMOUNT",
                "total_amount": "150",
            },
            format="json",
        )
        self.assertEqual(quick.status_code, 201)
        item = self.client.post(
            self.url,
            {
                "customer_id": str(self.customer.pk),
                "entry_date": "2026-12-14",
                "entry_mode": "ITEM_WISE",
                "items": [{"item_name": "Rice", "quantity": "1", "unit": "kg", "unit_price": "60"}],
            },
            format="json",
        )
        self.assertEqual(item.status_code, 201)

        history = self.client.get(
            f"/api/businesses/{self.business.pk}/customers/{self.customer.pk}/khata/",
            {"start_date": "2026-12-14", "end_date": "2026-12-14"},
        )
        self.assertEqual(history.status_code, 200)
        self.assertEqual(history.data["count"], 2)

        daily = self.client.get(
            f"/api/businesses/{self.business.pk}/khata/summary/daily/",
            {"entry_date": "2026-12-14"},
        )
        self.assertEqual(daily.status_code, 200)
        self.assertEqual(str(daily.data["total_amount"]), "210.00")
        self.assertEqual(daily.data["entry_count"], 2)

        entry_id = quick.data["id"]
        reverse_url = f"/api/businesses/{self.business.pk}/khata/entries/{entry_id}/reverse/"
        missing_reason = self.client.post(reverse_url, {}, format="json")
        self.assertEqual(missing_reason.status_code, 400)

        reversed = self.client.post(
            reverse_url,
            {"reason": "Incorrect amount entered"},
            format="json",
        )
        self.assertEqual(reversed.status_code, 200)
        self.assertEqual(reversed.data["status"], "REVERSED")
        self.assertEqual(reversed.data["reversal_reason"], "Incorrect amount entered")
        self.assertEqual(reversed.data["reversed_by"], self.owner.pk)
        self.assertIsNotNone(reversed.data["reversed_at"])

        duplicate_reverse = self.client.post(
            reverse_url,
            {"reason": "Again"},
            format="json",
        )
        self.assertEqual(duplicate_reverse.status_code, 400)

        daily = self.client.get(
            f"/api/businesses/{self.business.pk}/khata/summary/daily/",
            {"entry_date": "2026-12-14"},
        )
        self.assertEqual(str(daily.data["total_amount"]), "60.00")
        self.assertEqual(daily.data["entry_count"], 1)

    def test_business_isolation_and_posted_entry_read_only(self):
        created = self.client.post(
            self.url,
            {
                "customer_id": str(self.customer.pk),
                "entry_date": "2026-12-14",
                "entry_mode": "QUICK_AMOUNT",
                "total_amount": "75",
            },
            format="json",
        )
        self.assertEqual(created.status_code, 201)
        entry_id = created.data["id"]

        other = APIClient()
        other.force_authenticate(self.other_owner)
        detail = other.get(
            f"/api/businesses/{self.business.pk}/khata/entries/{entry_id}/"
        )
        self.assertEqual(detail.status_code, 404)

        patch = self.client.patch(
            f"/api/businesses/{self.business.pk}/khata/entries/{entry_id}/",
            {"total_amount": "999"},
            format="json",
        )
        delete = self.client.delete(
            f"/api/businesses/{self.business.pk}/khata/entries/{entry_id}/"
        )
        self.assertEqual(patch.status_code, 405)
        self.assertEqual(delete.status_code, 405)


class PaymentAPITests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = User.objects.create_user(
            email="payment-owner@example.com",
            password="StrongPaymentPass123!",
        )
        cls.other_owner = User.objects.create_user(
            email="payment-other-owner@example.com",
            password="StrongPaymentPass123!",
        )
        cls.business_type, _ = BusinessType.objects.get_or_create(
            slug="payment-test-grocery",
            defaults={"name": "Payment Test Grocery"},
        )
        cls.business = Business.objects.create(
            business_name="Payment Test Shop A",
            business_type=cls.business_type,
            owner=cls.owner,
            business_code="PAYMENT-SHOP-A",
            contact_number="+919876543230",
            address="Payment Road",
        )
        cls.other_business = Business.objects.create(
            business_name="Payment Test Shop B",
            business_type=cls.business_type,
            owner=cls.other_owner,
            business_code="PAYMENT-SHOP-B",
            contact_number="+919876543231",
            address="Other Payment Road",
        )
        cls.customer = Customer.objects.create(
            business=cls.business,
            name="Asha Payment",
            mobile_number="+919876543232",
            created_by=cls.owner,
            updated_by=cls.owner,
        )
        cls.other_customer = Customer.objects.create(
            business=cls.other_business,
            name="Other Payment Customer",
            mobile_number="+919876543233",
            created_by=cls.other_owner,
            updated_by=cls.other_owner,
        )

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(self.owner)
        self.url = f"/api/businesses/{self.business.pk}/payments/"

    def create_payment(self, *, amount="25.00", payment_date="2026-12-14", **values):
        payload = {
            "customer_id": str(self.customer.pk),
            "payment_date": payment_date,
            "amount": amount,
            "payment_method": "CASH",
            **values,
        }
        return self.client.post(self.url, payload, format="json")

    def test_receipt_numbers_are_sequential_and_payment_is_scoped(self):
        first = self.create_payment()
        second = self.create_payment(amount="15")

        self.assertEqual(first.status_code, 201, first.data)
        self.assertEqual(second.status_code, 201, second.data)
        self.assertEqual(first.data["receipt_number"], "PAY-00000001")
        self.assertEqual(second.data["receipt_number"], "PAY-00000002")

        other_client = APIClient()
        other_client.force_authenticate(self.other_owner)
        detail = other_client.get(
            f"/api/businesses/{self.business.pk}/payments/{first.data['id']}/"
        )
        self.assertEqual(detail.status_code, 404)

    def test_rejects_cross_business_and_archived_customers(self):
        cross_business = self.create_payment(customer_id=str(self.other_customer.pk))
        self.assertEqual(cross_business.status_code, 400)

        self.customer.is_active = False
        self.customer.save(update_fields=["is_active", "updated_at"])
        archived = self.create_payment()
        self.assertEqual(archived.status_code, 400)

    def test_account_summary_and_paged_ledger_keep_running_balance(self):
        purchase = KhataEntry.objects.create(
            business=self.business,
            customer=self.customer,
            entry_date="2026-12-14",
            total_amount="150.00",
            created_by=self.owner,
        )
        response = self.create_payment()
        self.assertEqual(response.status_code, 201, response.data)

        account = self.client.get(
            f"/api/businesses/{self.business.pk}/customers/{self.customer.pk}/account/"
        )
        ledger = self.client.get(
            f"/api/businesses/{self.business.pk}/customers/{self.customer.pk}/ledger/",
            {"page_size": 1},
        )

        self.assertEqual(account.status_code, 200)
        self.assertEqual(str(account.data["purchases_total"]), "150.00")
        self.assertEqual(str(account.data["payments_total"]), "25.00")
        self.assertEqual(str(account.data["outstanding_balance"]), "125.00")
        self.assertEqual(ledger.data["count"], 2)
        self.assertEqual(len(ledger.data["results"]), 1)
        self.assertEqual(
            str(ledger.data["results"][0]["running_balance"]),
            "125.00",
        )

        self.assertEqual(purchase.customer_id, self.customer.pk)
        second_page = self.client.get(
            f"/api/businesses/{self.business.pk}/customers/{self.customer.pk}/ledger/",
            {"page": 2, "page_size": 1},
        )
        self.assertEqual(
            str(second_page.data["results"][0]["running_balance"]),
            "150.00",
        )

    def test_reversal_is_audited_and_does_not_reduce_the_balance(self):
        created = self.create_payment()
        payment_id = created.data["id"]
        reverse_url = f"{self.url}{payment_id}/reverse/"
        missing_reason = self.client.post(reverse_url, {}, format="json")
        reversed_payment = self.client.post(
            reverse_url,
            {"reason": "Payment entered against the wrong customer"},
            format="json",
        )
        account = self.client.get(
            f"/api/businesses/{self.business.pk}/customers/{self.customer.pk}/account/"
        )
        repeated = self.client.post(
            reverse_url,
            {"reason": "Repeat reversal"},
            format="json",
        )

        self.assertEqual(missing_reason.status_code, 400)
        self.assertEqual(reversed_payment.status_code, 200)
        self.assertEqual(reversed_payment.data["status"], Payment.Status.REVERSED)
        self.assertEqual(
            reversed_payment.data["reversal_reason"],
            "Payment entered against the wrong customer",
        )
        self.assertEqual(str(account.data["payments_total"]), "0.00")
        self.assertEqual(repeated.status_code, 400)

    def test_summary_separates_outstanding_balances_from_customer_advances(self):
        KhataEntry.objects.create(
            business=self.business,
            customer=self.customer,
            entry_date="2026-12-14",
            total_amount="100.00",
            created_by=self.owner,
        )
        other_customer = Customer.objects.create(
            business=self.business,
            name="Credit Customer",
            created_by=self.owner,
            updated_by=self.owner,
        )
        KhataEntry.objects.create(
            business=self.business,
            customer=other_customer,
            entry_date="2026-12-14",
            total_amount="50.00",
            created_by=self.owner,
        )
        self.create_payment(amount="120.00", payment_method="UPI")

        summary = self.client.get(
            f"/api/businesses/{self.business.pk}/payments/summary/",
            {"start_date": "2026-12-14", "end_date": "2026-12-14"},
        )
        account = self.client.get(
            f"/api/businesses/{self.business.pk}/customers/{self.customer.pk}/account/"
        )

        self.assertEqual(summary.status_code, 200)
        self.assertEqual(str(summary.data["total_collected"]), "120.00")
        self.assertEqual(str(summary.data["by_method"]["UPI"]), "120.00")
        self.assertEqual(str(summary.data["outstanding_total"]), "50.00")
        self.assertEqual(str(summary.data["customer_advance_total"]), "20.00")
        self.assertEqual(str(account.data["outstanding_balance"]), "-20.00")
        self.assertEqual(account.data["account_status"], "ADVANCE")


@skipIf(connection.vendor != "postgresql", "PostgreSQL row-level locking is required.")
class PaymentReceiptConcurrencyTests(TransactionTestCase):
    reset_sequences = True

    def setUp(self):
        self.owner = User.objects.create_user(
            email=f"payment-concurrency-{uuid.uuid4().hex}@example.com",
            password="StrongConcurrencyPass123!",
        )
        business_type, _ = BusinessType.objects.get_or_create(
            slug="payment-concurrency-test",
            defaults={"name": "Payment Concurrency Test"},
        )
        self.business = Business.objects.create(
            business_name="Payment Concurrency Shop",
            business_type=business_type,
            owner=self.owner,
            business_code=f"PAYCONC-{uuid.uuid4().hex[:12]}",
            contact_number="+919876543234",
            address="Test Road",
        )
        self.customer = Customer.objects.create(
            business=self.business,
            name="Concurrent Payment Customer",
            created_by=self.owner,
            updated_by=self.owner,
        )

    def test_concurrent_payments_receive_distinct_sequential_receipts(self):
        start_requests = Barrier(2)
        url = f"/api/businesses/{self.business.pk}/payments/"

        def create_payment(_):
            close_old_connections()
            try:
                client = APIClient(HTTP_HOST="localhost")
                client.force_authenticate(self.owner)
                start_requests.wait(timeout=10)
                response = client.post(
                    url,
                    {
                        "customer_id": str(self.customer.pk),
                        "payment_date": "2026-12-14",
                        "amount": "10.00",
                        "payment_method": "CASH",
                    },
                    format="json",
                )
                return response.status_code, response.data
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(create_payment, range(2)))

        self.assertEqual([status_code for status_code, _ in results], [201, 201])
        self.assertEqual(
            sorted(data["receipt_number"] for _, data in results),
            ["PAY-00000001", "PAY-00000002"],
        )
        self.assertEqual(
            Payment.objects.filter(business=self.business).count(),
            2,
        )
