from rest_framework import serializers

from apps.audit.models import AgentRun
from apps.campaigns.models import Campaign
from apps.companies.models import Company
from apps.qualification.models import Qualification


class CampaignSerializer(serializers.ModelSerializer):
    class Meta:
        model = Campaign
        fields = [
            "id",
            "name",
            "segment",
            "filters",
            "scoring_config",
            "scoring_version",
            "enabled",
            "created_at",
            "updated_at",
        ]


class CompanySerializer(serializers.ModelSerializer):
    class Meta:
        model = Company
        fields = [
            "id",
            "enterprise_number",
            "name",
            "domain",
            "website",
            "region",
            "nace_codes",
            "created_at",
            "updated_at",
        ]


class QualificationSerializer(serializers.ModelSerializer):
    class Meta:
        model = Qualification
        fields = [
            "id",
            "company",
            "campaign",
            "score",
            "reasoning",
            "status",
            "scoring_version",
            "evaluated_at",
        ]


class AgentRunSerializer(serializers.ModelSerializer):
    class Meta:
        model = AgentRun
        fields = [
            "id",
            "workflow_type",
            "status",
            "started_at",
            "finished_at",
            "input_data",
            "result_data",
            "error_message",
            "created_at",
        ]
