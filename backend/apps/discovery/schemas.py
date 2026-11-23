import re
from datetime import datetime
from enum import StrEnum
from string import Formatter
from typing import Literal

from django.core.exceptions import ValidationError as DjangoValidationError
from pydantic import (
    AnyHttpUrl,
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

from apps.companies.enterprise_number import normalize_enterprise_number


class DiscoveryRegion(StrEnum):
    WALLONIA = "wallonia"
    BRUSSELS = "brussels"
    FLANDERS = "flanders"
    UNKNOWN = "unknown"


class DiscoveryLanguage(StrEnum):
    FRENCH = "fr"
    DUTCH = "nl"
    ENGLISH = "en"


class CampaignDiscoveryConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    regions: list[DiscoveryRegion] = Field(
        default_factory=lambda: [
            DiscoveryRegion.WALLONIA,
            DiscoveryRegion.BRUSSELS,
        ]
    )
    nace_codes: list[str] = Field(default_factory=list)
    sector_categories: list[str] = Field(default_factory=list)
    include_keywords: list[str] = Field(default_factory=list)
    include_keywords_by_language: dict[DiscoveryLanguage, list[str]] = Field(
        default_factory=dict
    )
    exclude_keywords: list[str] = Field(default_factory=list)
    query_templates: list[str] = Field(default_factory=list)
    query_templates_by_language: dict[DiscoveryLanguage, list[str]] = Field(
        default_factory=dict
    )
    languages: list[DiscoveryLanguage] = Field(
        default_factory=lambda: [DiscoveryLanguage.FRENCH]
    )

    @field_validator("nace_codes")
    @classmethod
    def validate_nace_codes(cls, values: list[str]) -> list[str]:
        for value in values:
            if not re.fullmatch(r"\d{2}(?:\.?\d{1,3})?", value):
                raise ValueError(f"Invalid NACE code: {value!r}")
        return values

    @field_validator("sector_categories", "include_keywords", "exclude_keywords")
    @classmethod
    def validate_nonempty_strings(cls, values: list[str]) -> list[str]:
        if any(not value.strip() for value in values):
            raise ValueError("Values must not be empty.")
        return [value.strip() for value in values]

    @field_validator("include_keywords_by_language")
    @classmethod
    def validate_localized_keywords(
        cls, values: dict[DiscoveryLanguage, list[str]]
    ) -> dict[DiscoveryLanguage, list[str]]:
        return {
            language: cls.validate_nonempty_strings(keywords)
            for language, keywords in values.items()
        }

    @field_validator("query_templates")
    @classmethod
    def validate_query_templates(cls, values: list[str]) -> list[str]:
        cls._validate_templates(values)
        return values

    @field_validator("query_templates_by_language")
    @classmethod
    def validate_localized_templates(
        cls, values: dict[DiscoveryLanguage, list[str]]
    ) -> dict[DiscoveryLanguage, list[str]]:
        return {
            language: cls._validate_template_values(templates)
            for language, templates in values.items()
        }

    @classmethod
    def _validate_template_values(cls, values: list[str]) -> list[str]:
        if any(not value.strip() for value in values):
            raise ValueError("Query templates must not be empty.")
        values = [value.strip() for value in values]
        cls._validate_templates(values)
        return values

    @staticmethod
    def _validate_templates(values: list[str]) -> None:
        allowed_fields = {"keyword", "region", "language"}
        for template in values:
            try:
                fields = {
                    field_name
                    for _, field_name, _, _ in Formatter().parse(template)
                    if field_name
                }
            except ValueError as exc:
                raise ValueError("Invalid query template.") from exc
            if not fields.issubset(allowed_fields):
                raise ValueError(
                    "Unsupported query template fields: "
                    f"{sorted(fields - allowed_fields)}"
                )


class SourceProvenance(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    source_key: str = Field(min_length=1, max_length=100)
    external_id: str = Field(min_length=1, max_length=255)
    url: AnyHttpUrl
    title: str = Field(default="", max_length=500)
    retrieved_at: datetime
    excerpt: str = Field(default="", max_length=2000)


class CandidateEstablishmentUnit(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    establishment_number: str = Field(pattern=r"^[0-9]{10}$")
    address: str = Field(default="", max_length=500)
    postal_code: str = Field(default="", max_length=20)
    region: DiscoveryRegion
    active: bool | None = None
    nace_codes: list[str] = Field(default_factory=list)


class CandidateCompany(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    external_id: str = Field(min_length=1, max_length=255)
    name: str = Field(min_length=1, max_length=255)
    enterprise_number: str | None = None
    address: str = Field(default="", max_length=500)
    postal_code: str = Field(default="", max_length=20)
    domain: str = Field(default="", max_length=253)
    website: AnyHttpUrl | None = None
    region: DiscoveryRegion
    active: bool | None = None
    nace_codes: list[str] = Field(default_factory=list)
    sector_categories: list[str] = Field(default_factory=list)
    search_text: str = Field(default="", max_length=5000)
    provenance: SourceProvenance
    establishment_units: list[CandidateEstablishmentUnit] = Field(default_factory=list)

    @field_validator("enterprise_number")
    @classmethod
    def normalize_enterprise_number(cls, value: str | None) -> str | None:
        try:
            return normalize_enterprise_number(value)
        except DjangoValidationError as exc:
            raise ValueError("; ".join(exc.messages)) from exc


class CandidateQuery(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    regions: list[DiscoveryRegion]
    limit: int = Field(gt=0)
    cursor: str | None = None


class SearchQuery(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    campaign: str
    region: DiscoveryRegion
    language: DiscoveryLanguage
    query: str = Field(min_length=1, max_length=500)


class SearchOrigin(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    campaign: str
    region: DiscoveryRegion
    language: DiscoveryLanguage
    query: str = Field(min_length=1, max_length=500)


class SearchResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    title: str = Field(min_length=1, max_length=500)
    url: AnyHttpUrl
    excerpt: str = Field(default="", max_length=2000)
    relevance_score: float | None = Field(default=None, ge=0, le=1)
    origins: list[SearchOrigin] = Field(default_factory=list)
    verified: Literal[False] = False
    provenance: SourceProvenance

    @model_validator(mode="after")
    def validate_provenance_url(self) -> "SearchResult":
        if self.url != self.provenance.url:
            raise ValueError("Search result URL must match its provenance URL.")
        return self


class ProviderPage[ItemT](BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    items: list[ItemT]
    next_cursor: str | None = None
    total_estimate: int | None = Field(default=None, ge=0)
    metadata: dict[str, str | int | float | bool | None] = Field(default_factory=dict)
