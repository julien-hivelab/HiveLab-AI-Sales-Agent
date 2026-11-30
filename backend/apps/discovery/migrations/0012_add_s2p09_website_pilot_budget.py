from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("discovery", "0011_websitepilotbudget_websitepilotcompanyusage"),
    ]

    operations = [
        migrations.AlterField(
            model_name="websitepilotbudget",
            name="key",
            field=models.CharField(
                choices=[
                    ("s2-p06-website", "S2-P06 website pilot"),
                    ("s2-p09-website", "S2-P09 website pilot"),
                ],
                max_length=50,
                primary_key=True,
                serialize=False,
            ),
        ),
    ]
