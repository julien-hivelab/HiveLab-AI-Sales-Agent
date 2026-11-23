import uuid

from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator, URLValidator
from django.db import models

from apps.companies.models import Company
from apps.discovery.models import SourceRecord


class CompanySignal(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    company = models.ForeignKey(
        Company, on_delete=models.CASCADE, related_name="signals"
    )
    source_record = models.ForeignKey(
        SourceRecord, on_delete=models.PROTECT, related_name="signals"
    )
    signal_type = models.CharField(max_length=100)
    description = models.TextField()
    confidence = models.FloatField(
        validators=[MinValueValidator(0), MaxValueValidator(1)]
    )
    observed_at = models.DateTimeField()
    created_at = models.DateTimeField(auto_now_add=True)

    def clean(self) -> None:
        super().clean()
        if not self.source_record_id:
            return
        record = SourceRecord.objects.filter(pk=self.source_record_id).first()
        if record is None:
            return
        if record.company_id is not None and record.company_id != self.company_id:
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
            )
        ]
