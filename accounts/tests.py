from django.test import TestCase

from .models import User


class UserModelTests(TestCase):
    def test_create_user_normalizes_email_and_hashes_password(self):
        user = User.objects.create_user(
            "  OWNER@EXAMPLE.COM ",
            "secure-password-123",
            first_name="Asha",
            last_name="Patel",
        )

        self.assertEqual(user.email, "owner@example.com")
        self.assertTrue(user.check_password("secure-password-123"))
        self.assertNotEqual(user.password, "secure-password-123")
        self.assertIsNotNone(user.pk)
