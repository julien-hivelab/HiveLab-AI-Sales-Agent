import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

SignalClassification = Literal["mention", "usage", "project", "need", "hiring"]


class CampaignSignalRule(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,99}$")
    category: str = Field(pattern=r"^[a-z][a-z0-9_]{0,99}$")
    classification: SignalClassification
    patterns: list[str] = Field(min_length=1, max_length=20)
    exclude_patterns: list[str] = Field(default_factory=list, max_length=20)
    confidence: float = Field(ge=0, le=1)

    @field_validator("patterns", "exclude_patterns")
    @classmethod
    def validate_patterns(cls, patterns: list[str]) -> list[str]:
        for pattern in patterns:
            if not pattern.strip() or len(pattern) > 256:
                raise ValueError("Signal patterns must contain 1 to 256 characters.")
            try:
                re.compile(pattern, re.IGNORECASE)
            except re.error as exc:
                raise ValueError(f"Invalid signal pattern: {pattern!r}") from exc
        return patterns


class CampaignSignalConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rules: list[CampaignSignalRule] = Field(default_factory=list, max_length=100)

    @model_validator(mode="after")
    def validate_unique_rule_ids(self) -> "CampaignSignalConfig":
        rule_ids = [rule.id for rule in self.rules]
        if len(rule_ids) != len(set(rule_ids)):
            raise ValueError("Signal rule IDs must be unique within a campaign.")
        return self
