from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("audit", "0001_initial"),
    ]

    operations = [
        migrations.AddConstraint(
            model_name="agentrun",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    status__in=["pending", "running", "completed", "failed"]
                ),
                name="agent_run_valid_status",
            ),
        ),
    ]
