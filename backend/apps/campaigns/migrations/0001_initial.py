import uuid

from django.core.validators import MinValueValidator
from django.db import migrations, models


class Migration(migrations.Migration):
    initial = True

    dependencies = []

    operations = [
        migrations.CreateModel(
            name="Campaign",
            fields=[
                (
                    "id",
                    models.UUIDField(
                        default=uuid.uuid4,
                        editable=False,
                        primary_key=True,
                        serialize=False,
                    ),
                ),
                ("name", models.CharField(max_length=150)),
                (
                    "segment",
                    models.CharField(
                        choices=[
                            ("odoo", "Odoo"),
                            ("retail", "Retail"),
                            ("industry", "Industry"),
                        ],
                        max_length=20,
                        unique=True,
                    ),
                ),
                ("filters", models.JSONField(blank=True, default=dict)),
                ("scoring_config", models.JSONField(blank=True, default=dict)),
                (
                    "scoring_version",
                    models.PositiveIntegerField(
                        default=1, validators=[MinValueValidator(1)]
                    ),
                ),
                ("enabled", models.BooleanField(default=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
            ],
            options={"ordering": ["segment"]},
        ),
        migrations.AddConstraint(
            model_name="campaign",
            constraint=models.CheckConstraint(
                condition=models.Q(("scoring_version__gte", 1)),
                name="campaign_scoring_version_positive",
            ),
        ),
    ]
