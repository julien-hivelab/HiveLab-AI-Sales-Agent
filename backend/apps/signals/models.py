import uuid

from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator, URLValidator
from django.db import models

from apps.campaigns.models import Campaign
from apps.companies.models import Company
from apps.discovery.models import SourceRecord


class CompanySignal(models.Model):
    class VerificationStatus(models.TextChoices):
        UNVERIFIED = "unverified", "Unverified"
        VERIFIED = "verified", "Verified"
        REJECTED = "rejected", "Rejected"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    company = models.ForeignKey(
        Company, on_delete=models.CASCADE, related_name="signals"
    )
    campaign = models.ForeignKey(
        Campaign,
        on_delete=models.PROTECT,
        related_name="signals",
    )
    source_record = models.ForeignKey(
        SourceRecord, on_delete=models.PROTECT, related_name="signals"
    )
    signal_type = models.CharField(max_length=100)
    description = models.TextField()
    evidence_excerpt = models.TextField(blank=True, default="")
    evidence_hash = models.CharField(max_length=64, blank=True, default="")
    rule_id = models.CharField(max_length=100, blank=True, default="")
    confidence = models.FloatField(
        validators=[MinValueValidator(0), MaxValueValidator(1)]
    )
    verification_status = models.CharField(
        max_length=16,
        choices=VerificationStatus.choices,
        default=VerificationStatus.UNVERIFIED,
    )
    observed_at = models.DateTimeField()
    published_at = models.DateTimeField(null=True, blank=True)
    retention_expires_at = models.DateTimeField(null=True, blank=True, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def clean(self) -> None:
        super().clean()
        errors = {}
        if not self.campaign_id:
            errors["campaign"] = "A campaign is required for a commercial signal."
        if not self.evidence_excerpt.strip():
            errors["evidence_excerpt"] = "A source excerpt is required."
        if not self.evidence_hash:
            errors["evidence_hash"] = "An evidence hash is required."
        if not self.rule_id:
            errors["rule_id"] = "A detection rule is required."
        if errors:
            raise ValidationError(errors)
        if not self.source_record_id:
            return
        record = SourceRecord.objects.filter(pk=self.source_record_id).first()
        if record is None:
            return
        if record.company_id != self.company_id:
            raise ValidationError(
                {"source_record": "The source record belongs to a different company."}
            )
        try:
            URLValidator(schemes=["http", "https"])(record.url)
        except ValidationError as exc:
            raise ValidationError(
                {"source_record": "The source record must have a valid HTTP(S) URL."}
            ) from exc

    class Meta:
        ordering = ["-observed_at"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(confidence__gte=0, confidence__lte=1),
                name="signal_confidence_0_1",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    verification_status__in=["unverified", "verified", "rejected"]
                ),
                name="signal_valid_verification_status",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(evidence_excerpt__gt="") & models.Q(evidence_hash__gt="")
                )
                & models.Q(rule_id__gt=""),
                name="signal_requires_evidence",
            ),
            models.UniqueConstraint(
                fields=[
                    "company",
                    "campaign",
                    "source_record",
                    "signal_type",
                    "evidence_hash",
                ],
                name="unique_signal_observation",
            ),
        ]
        indexes = [
            models.Index(
                fields=["campaign", "signal_type", "verification_status"],
                name="signal_campaign_status_idx",
            )
        ]
