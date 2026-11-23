import uuid

from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.db import models


class Campaign(models.Model):
    class Segment(models.TextChoices):
        ODOO = "odoo", "Odoo"
        RETAIL = "retail", "Retail"
        INDUSTRY = "industry", "Industry"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=150)
    segment = models.CharField(max_length=20, choices=Segment.choices, unique=True)
    filters = models.JSONField(default=dict, blank=True)
    scoring_config = models.JSONField(default=dict, blank=True)
    scoring_version = models.PositiveIntegerField(
        default=1, validators=[MinValueValidator(1)]
    )
    enabled = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["segment"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(segment__in=["odoo", "retail", "industry"]),
                name="campaign_valid_segment",
            ),
            models.CheckConstraint(
                condition=models.Q(scoring_version__gte=1),
                name="campaign_scoring_version_positive",
            ),
        ]

    def __str__(self) -> str:
        return self.name

    def clean(self) -> None:
        super().clean()
        if not isinstance(self.filters, dict):
            raise ValidationError({"filters": "Campaign filters must be an object."})

        discovery_config = self.filters.get("discovery")
        from pydantic import ValidationError as PydanticValidationError

        if discovery_config is not None:
            from apps.discovery.schemas import CampaignDiscoveryConfig

            try:
                CampaignDiscoveryConfig.model_validate(discovery_config)
            except PydanticValidationError as exc:
                raise ValidationError({"filters": str(exc)}) from exc

        if "signals" in self.filters:
            from apps.signals.schemas import CampaignSignalConfig

            try:
                CampaignSignalConfig.model_validate(self.filters["signals"])
            except PydanticValidationError as exc:
                raise ValidationError({"filters": str(exc)}) from exc
