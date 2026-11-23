import uuid

from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models

from apps.campaigns.models import Campaign
from apps.companies.models import Company


class Qualification(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        QUALIFIED = "qualified", "Qualified"
        REJECTED = "rejected", "Rejected"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    company = models.ForeignKey(
        Company, on_delete=models.CASCADE, related_name="qualifications"
    )
    campaign = models.ForeignKey(
        Campaign, on_delete=models.CASCADE, related_name="qualifications"
    )
    score = models.PositiveSmallIntegerField(
        validators=[MinValueValidator(0), MaxValueValidator(100)]
    )
    reasoning = models.JSONField(default=dict, blank=True)
    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.PENDING
    )
    scoring_version = models.PositiveIntegerField(
        default=1, validators=[MinValueValidator(1)]
    )
    evaluated_at = models.DateTimeField()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["company", "campaign"], name="unique_company_campaign"
            ),
            models.CheckConstraint(
                condition=models.Q(score__gte=0, score__lte=100),
                name="qualification_score_0_100",
            ),
            models.CheckConstraint(
                condition=models.Q(scoring_version__gte=1),
                name="qualification_scoring_version_positive",
            ),
            models.CheckConstraint(
                condition=models.Q(status__in=["pending", "qualified", "rejected"]),
                name="qualification_valid_status",
            ),
        ]
        ordering = ["-score", "company__name"]
