from typing import Any

from django.core.exceptions import ValidationError
from django.db import transaction

from apps.companies.enterprise_number import normalize_enterprise_number
from apps.companies.models import Company


class CompanyService:
    @staticmethod
    def normalize_enterprise_number(value: str | None) -> str | None:
        return normalize_enterprise_number(value)

    @staticmethod
    def find_existing_company(enterprise_number: str | None) -> Company | None:
        normalized = normalize_enterprise_number(enterprise_number)
        if normalized is None:
            return None
        return Company.objects.filter(enterprise_number=normalized).first()

    @staticmethod
    def create_or_update_company(
        *,
        name: str,
        enterprise_number: str | None = None,
        **attributes: Any,
    ) -> Company:
        company, _ = CompanyService.create_or_update_company_with_status(
            name=name,
            enterprise_number=enterprise_number,
            **attributes,
        )
        return company

    @staticmethod
    @transaction.atomic
    def create_or_update_company_with_status(
        *,
        name: str,
        enterprise_number: str | None = None,
        **attributes: Any,
    ) -> tuple[Company, bool]:
        allowed_fields = {
            "address",
            "domain",
            "is_active",
            "nace_codes",
            "postal_code",
            "region",
            "website",
        }
        unsupported_fields = attributes.keys() - allowed_fields
        if unsupported_fields:
            fields = ", ".join(sorted(unsupported_fields))
            raise ValidationError(f"Unsupported company field(s): {fields}")

        normalized = normalize_enterprise_number(enterprise_number)
        values = {key: value for key, value in attributes.items() if value is not None}
        candidate = Company(name=name, enterprise_number=normalized, **values)
        candidate.full_clean(validate_unique=False)
        if normalized is None:
            candidate.save()
            return candidate, True

        company, created = Company.objects.select_for_update().get_or_create(
            enterprise_number=normalized,
            defaults={"name": name, **values},
        )
        if created:
            return company, True

        company.name = name
        for field, value in values.items():
            setattr(company, field, value)
        company.full_clean()
        company.save()
        return company, False
