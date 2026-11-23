from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("companies", "0001_initial"),
    ]

    operations = [
        migrations.AddConstraint(
            model_name="company",
            constraint=models.CheckConstraint(
                condition=models.Q(enterprise_number__isnull=True)
                | models.Q(enterprise_number__regex=r"^[0-9]{10}$"),
                name="company_enterprise_number_canonical",
            ),
        ),
    ]
