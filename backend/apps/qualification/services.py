from datetime import datetime
from typing import Any

from django.core.exceptions import ValidationError
from django.db import transaction

from apps.campaigns.models import Campaign
from apps.companies.models import Company
from apps.qualification.models import Qualification


class QualificationService:
    @staticmethod
    @transaction.atomic
    def create_or_update_qualification(
        *,
        company: Company,
        campaign: Campaign,
        score: int,
        evaluated_at: datetime,
        **attributes: Any,
    ) -> Qualification:
        if (
            isinstance(score, bool)
            or not isinstance(score, int)
            or not 0 <= score <= 100
        ):
            raise ValueError(
                "Qualification score must be an integer between 0 and 100."
            )
        unsupported_fields = attributes.keys() - {
            "reasoning",
            "status",
            "scoring_version",
        }
        if unsupported_fields:
            fields = ", ".join(sorted(unsupported_fields))
            raise ValidationError(f"Unsupported qualification field(s): {fields}")
        version = attributes.get("scoring_version", campaign.scoring_version)
        if isinstance(version, bool) or not isinstance(version, int) or version < 1:
            raise ValidationError(
                {"scoring_version": "Scoring version must be a positive integer."}
            )
        defaults = {
            "score": score,
            "evaluated_at": evaluated_at,
            "scoring_version": version,
            **attributes,
        }
        candidate = Qualification(company=company, campaign=campaign, **defaults)
        candidate.full_clean(validate_unique=False, validate_constraints=False)
        qualification, _ = Qualification.objects.update_or_create(
            company=company,
            campaign=campaign,
            defaults=defaults,
        )
        return qualification

    @staticmethod
    def get_qualified_companies():
        return Company.objects.filter(
            qualifications__status=Qualification.Status.QUALIFIED
        ).distinct()
