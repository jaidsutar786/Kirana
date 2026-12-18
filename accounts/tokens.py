from django.contrib.auth.tokens import PasswordResetTokenGenerator


class AccountPasswordResetTokenGenerator(PasswordResetTokenGenerator):
    def _make_hash_value(self, user, timestamp):
        return f"{user.pk}{user.password}{timestamp}{user.is_active}{user.email}{user.phone_number}"


password_reset_token = AccountPasswordResetTokenGenerator()
