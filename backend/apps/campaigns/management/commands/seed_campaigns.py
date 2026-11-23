from django.core.management.base import BaseCommand, CommandError

from apps.campaigns.models import Campaign
from apps.discovery.defaults import default_discovery_config
from apps.signals.defaults import default_signal_config

DEFAULT_CAMPAIGNS = (
    {
        "name": "Intégration Odoo",
        "segment": Campaign.Segment.ODOO,
        "filters": {
            "regions": ["Wallonie", "Bruxelles"],
            "discovery": default_discovery_config(Campaign.Segment.ODOO),
            "signals": default_signal_config(Campaign.Segment.ODOO),
        },
        "scoring_config": {},
    },
    {
        "name": "Retail et distribution",
        "segment": Campaign.Segment.RETAIL,
        "filters": {
            "regions": ["Wallonie", "Bruxelles"],
            "discovery": default_discovery_config(Campaign.Segment.RETAIL),
            "signals": default_signal_config(Campaign.Segment.RETAIL),
        },
        "scoring_config": {},
    },
    {
        "name": "Industrie et logistique",
        "segment": Campaign.Segment.INDUSTRY,
        "filters": {
            "regions": ["Wallonie", "Bruxelles"],
            "discovery": default_discovery_config(Campaign.Segment.INDUSTRY),
            "signals": default_signal_config(Campaign.Segment.INDUSTRY),
        },
        "scoring_config": {},
    },
)


class Command(BaseCommand):
    help = "Create the three initial sales campaigns without overwriting existing ones."

    def handle(self, *args, **options) -> None:
        for campaign_data in DEFAULT_CAMPAIGNS:
            filters = campaign_data["filters"].copy()
            campaign, created = Campaign.objects.get_or_create(
                segment=campaign_data["segment"],
                defaults={
                    key: value
                    for key, value in campaign_data.items()
                    if key != "segment"
                },
            )
            action = "Created" if created else "Already exists"
            if not created:
                existing_filters = campaign.filters
                if not isinstance(existing_filters, dict):
                    raise CommandError(f"Invalid filters for campaign: {campaign.name}")

                merged_filters = existing_filters.copy()
                if "regions" not in merged_filters:
                    merged_filters["regions"] = filters["regions"]
                if "discovery" not in merged_filters:
                    merged_filters["discovery"] = filters["discovery"]
                else:
                    discovery = merged_filters["discovery"]
                    if isinstance(discovery, dict):
                        discovery = discovery.copy()
                        merged_filters["discovery"] = discovery
                        default_discovery = filters["discovery"]
                        for key in (
                            "include_keywords_by_language",
                            "query_templates_by_language",
                        ):
                            if key not in discovery:
                                discovery[key] = default_discovery[key]
                if "signals" not in merged_filters:
                    merged_filters["signals"] = filters["signals"]
                if merged_filters != existing_filters:
                    campaign.filters = merged_filters
                    campaign.save(update_fields=["filters", "updated_at"])
                    action = "Added default campaign filters to"
            self.stdout.write(f"{action} campaign: {campaign.name}")
