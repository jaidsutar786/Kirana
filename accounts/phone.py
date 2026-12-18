import re

from rest_framework import serializers


def normalize_indian_mobile(value):
    mobile = re.sub(r"[\s().-]", "", value)
    if mobile.startswith("+91"):
        mobile = mobile[3:]
    elif mobile.startswith("91") and len(mobile) == 12:
        mobile = mobile[2:]
    elif mobile.startswith("0") and len(mobile) == 11:
        mobile = mobile[1:]
    if not re.fullmatch(r"[6-9]\d{9}", mobile):
        raise serializers.ValidationError(
            "Enter a valid Indian mobile number with 10 digits."
        )
    return f"+91{mobile}"
