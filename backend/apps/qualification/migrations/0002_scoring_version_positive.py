import django.core.validators
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("qualification", "0001_initial"),
    ]

    operations = [
        migrations.AlterField(
            model_name="qualification",
            name="scoring_version",
            field=models.PositiveIntegerField(
                default=1, validators=[django.core.validators.MinValueValidator(1)]
            ),
        ),
        migrations.AddConstraint(
            model_name="qualification",
            constraint=models.CheckConstraint(
                condition=models.Q(scoring_version__gte=1),
                name="qualification_scoring_version_positive",
            ),
        ),
        migrations.AddConstraint(
            model_name="qualification",
            constraint=models.CheckConstraint(
                condition=models.Q(status__in=["pending", "qualified", "rejected"]),
                name="qualification_valid_status",
            ),
        ),
    ]
