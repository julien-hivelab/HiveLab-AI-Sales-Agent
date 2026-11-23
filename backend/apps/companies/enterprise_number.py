import re

from django.core.exceptions import ValidationError


def normalize_enterprise_number(value: str | None) -> str | None:
    """Return a canonical 10-digit number after checksum validation."""
    if value is None or not value.strip():
        return None

    normalized = value.strip().upper()
    if normalized.startswith("BE"):
        normalized = normalized[2:]
    normalized = re.sub(r"[ .-]", "", normalized)

    if not re.fullmatch(r"[0-9]{10}", normalized):
        raise ValidationError(
            "A Belgian enterprise number must contain exactly 10 digits.",
            code="invalid_enterprise_number",
        )

    expected_check_digits = 97 - (int(normalized[:8]) % 97)
    if int(normalized[8:]) != expected_check_digits:
        raise ValidationError(
            "The Belgian enterprise number has an invalid checksum.",
            code="invalid_enterprise_number_checksum",
        )
    return normalized


def validate_enterprise_number(value: str) -> None:
    if normalize_enterprise_number(value) != value:
        raise ValidationError(
            "The enterprise number must be stored as 10 unformatted digits.",
            code="noncanonical_enterprise_number",
        )
