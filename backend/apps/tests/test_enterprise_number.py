import pytest
from django.core.exceptions import ValidationError

from apps.companies.enterprise_number import normalize_enterprise_number


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("0123.456.749", "0123456749"),
        ("BE 0123.456.749", "0123456749"),
        ("0123456749", "0123456749"),
        ("", None),
        (None, None),
    ],
)
def test_normalize_enterprise_number(value, expected):
    assert normalize_enterprise_number(value) == expected


@pytest.mark.parametrize(
    "value",
    ["123", "0123456748", "BE0123456748", "01234/56749", "０１２３４５６７４９"],
)
def test_reject_invalid_enterprise_number(value):
    with pytest.raises(ValidationError):
        normalize_enterprise_number(value)
