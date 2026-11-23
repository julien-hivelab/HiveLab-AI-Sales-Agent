from django.core.management.base import BaseCommand

from apps.campaigns.models import Campaign

DEFAULT_CAMPAIGNS = (
    {
        "name": "Intégration Odoo",
        "segment": Campaign.Segment.ODOO,
        "filters": {"regions": ["Wallonie", "Bruxelles"]},
        "scoring_config": {},
    },
    {
        "name": "Retail et distribution",
        "segment": Campaign.Segment.RETAIL,
        "filters": {"regions": ["Wallonie", "Bruxelles"]},
        "scoring_config": {},
    },
    {
        "name": "Industrie et logistique",
        "segment": Campaign.Segment.INDUSTRY,
        "filters": {"regions": ["Wallonie", "Bruxelles"]},
        "scoring_config": {},
    },
)


class Command(BaseCommand):
    help = "Create the three initial sales campaigns without overwriting existing ones."

    def handle(self, *args, **options) -> None:
        for campaign_data in DEFAULT_CAMPAIGNS:
            campaign, created = Campaign.objects.get_or_create(
                segment=campaign_data["segment"],
                defaults={
                    key: value
                    for key, value in campaign_data.items()
                    if key != "segment"
                },
            )
            action = "Created" if created else "Already exists"
            self.stdout.write(f"{action} campaign: {campaign.name}")
