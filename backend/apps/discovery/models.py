import uuid

from django.core.validators import RegexValidator
from django.db import models

from apps.companies.models import Company


class DataSource(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=150)
    source_type = models.CharField(max_length=50)
    base_url = models.URLField(max_length=500, blank=True)
    license_info = models.TextField(blank=True)
    enabled = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name", "id"]

    def __str__(self) -> str:
        return self.name


class SourceRecord(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    company = models.ForeignKey(
        Company,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="source_records",
    )
    source = models.ForeignKey(
        DataSource, on_delete=models.PROTECT, related_name="records"
    )
    external_id = models.CharField(max_length=255, null=True, blank=True)
    url = models.URLField(max_length=1000, blank=True)
    title = models.CharField(max_length=500, blank=True)
    content_hash = models.CharField(max_length=128, blank=True)
    retrieved_at = models.DateTimeField()
    metadata = models.JSONField(default=dict, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["source", "external_id"],
                condition=models.Q(external_id__isnull=False)
                & ~models.Q(external_id=""),
                name="unique_source_external_id",
            )
        ]
        ordering = ["-retrieved_at"]


class EstablishmentUnit(models.Model):
    establishment_number = models.CharField(
        max_length=10,
        unique=True,
        validators=[RegexValidator(r"^[0-9]{10}$")],
    )
    company = models.ForeignKey(
        Company,
        on_delete=models.CASCADE,
        related_name="establishment_units",
    )
    address = models.CharField(max_length=500, blank=True)
    postal_code = models.CharField(max_length=20, blank=True)
    region = models.CharField(max_length=30, blank=True)
    is_active = models.BooleanField(null=True, blank=True)
    nace_codes = models.JSONField(default=list, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["establishment_number"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(establishment_number__regex=r"^[0-9]{10}$"),
                name="establishment_number_canonical",
            )
        ]

    def __str__(self) -> str:
        return self.establishment_number
