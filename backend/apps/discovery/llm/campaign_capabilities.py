import json
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from apps.campaigns.models import Campaign
from apps.discovery.llm.service import AnalysisInputError


class _CapabilitiesModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class CampaignCapability(_CapabilitiesModel):
    label: str = Field(min_length=1, max_length=100)
    solution_ids: list[str] = Field(min_length=1)


class CampaignCapabilities(_CapabilitiesModel):
    version: int = Field(ge=1)
    solutions: dict[str, str] = Field(min_length=1)
    campaigns: dict[str, CampaignCapability] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_references(self):
        valid_segments = {value for value, _ in Campaign.Segment.choices}
        if set(self.campaigns) - valid_segments:
            raise ValueError("Configuration contains an unknown campaign segment.")
        if any(
            not identifier or not label.strip()
            for identifier, label in self.solutions.items()
        ):
            raise ValueError("Solution identifiers and labels must be non-empty.")
        for campaign in self.campaigns.values():
            if len(campaign.solution_ids) != len(set(campaign.solution_ids)):
                raise ValueError("Campaign solution identifiers must be unique.")
            if set(campaign.solution_ids) - self.solutions.keys():
                raise ValueError("Campaign references an unknown solution identifier.")
        return self


def load_campaign_capabilities() -> CampaignCapabilities:
    config_path = Path(__file__).with_name("campaign_capabilities.json")
    try:
        raw: Any = json.loads(config_path.read_text(encoding="utf-8"))
        config = CampaignCapabilities.model_validate(raw)
    except (OSError, json.JSONDecodeError, ValidationError) as exc:
        raise AnalysisInputError(
            "The campaign capabilities configuration is invalid."
        ) from exc
    expected_segments = {value for value, _ in Campaign.Segment.choices}
    if set(config.campaigns) != expected_segments:
        raise AnalysisInputError(
            "The campaign capabilities configuration must define every campaign."
        )
    return config
