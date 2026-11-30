import uuid

from django.core.validators import MaxLengthValidator
from django.db import models

from apps.companies.enterprise_number import validate_enterprise_number


class Company(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    enterprise_number = models.CharField(
        max_length=10,
        unique=True,
        null=True,
        blank=True,
        validators=[validate_enterprise_number, MaxLengthValidator(10)],
    )
    name = models.CharField(max_length=255)
    address = models.CharField(max_length=500, blank=True)
    postal_code = models.CharField(max_length=20, blank=True)
    domain = models.CharField(max_length=253, blank=True)
    website = models.URLField(max_length=500, blank=True)
    region = models.CharField(max_length=100, blank=True)
    is_active = models.BooleanField(null=True, blank=True)
    is_simulated = models.BooleanField(default=False, db_index=True)
    nace_codes = models.JSONField(default=list, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name", "id"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(enterprise_number__isnull=True)
                | models.Q(enterprise_number__regex=r"^[0-9]{10}$"),
                name="company_enterprise_number_canonical",
            )
        ]

    def __str__(self) -> str:
        return self.name
