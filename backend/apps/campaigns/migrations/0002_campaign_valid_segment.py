from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("campaigns", "0001_initial"),
    ]

    operations = [
        migrations.AddConstraint(
            model_name="campaign",
            constraint=models.CheckConstraint(
                condition=models.Q(segment__in=["odoo", "retail", "industry"]),
                name="campaign_valid_segment",
            ),
        ),
    ]
