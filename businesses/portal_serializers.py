from rest_framework import serializers

from accounts.phone import normalize_indian_mobile


class PortalPINLoginSerializer(serializers.Serializer):
    mobile_number = serializers.CharField(max_length=30)
    pin = serializers.RegexField(r"^\d{6}$", max_length=6, min_length=6)

    def validate_mobile_number(self, value):
        return normalize_indian_mobile(value)


class PortalPINSetupSerializer(serializers.Serializer):
    pin = serializers.RegexField(r"^\d{6}$", max_length=6, min_length=6)
    confirm_pin = serializers.RegexField(r"^\d{6}$", max_length=6, min_length=6)

    def validate(self, attrs):
        if attrs["pin"] != attrs["confirm_pin"]:
            raise serializers.ValidationError({"confirm_pin": "PINs do not match."})
        if (
            len(set(attrs["pin"])) == 1
            or attrs["pin"][:3] == attrs["pin"][3:]
            or attrs["pin"] in {
                "012345",
                "123456",
                "654321",
                "987654",
            }
        ):
            raise serializers.ValidationError({"pin": "Choose a less predictable six-digit PIN."})
        return attrs


class PortalProfileSerializer(serializers.Serializer):
    display_name = serializers.CharField(max_length=120, allow_blank=True, required=True)

    def validate_display_name(self, value):
        return value.strip()
