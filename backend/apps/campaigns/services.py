from apps.campaigns.models import Campaign


class CampaignService:
    @staticmethod
    def get_active_campaigns():
        return Campaign.objects.filter(enabled=True)

    @staticmethod
    def get_campaign_config(segment: str) -> dict[str, object]:
        campaign = Campaign.objects.get(segment=segment, enabled=True)
        return {
            "filters": campaign.filters,
            "scoring_config": campaign.scoring_config,
            "scoring_version": campaign.scoring_version,
        }
