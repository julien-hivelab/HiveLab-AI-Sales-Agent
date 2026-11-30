from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class EvidenceBoundStatement(StrictModel):
    text: str = Field(min_length=1, max_length=2000)
    source_ids: list[str] = Field(min_length=1)


class BusinessModelAssessment(StrictModel):
    label: Literal[
        "retail",
        "wholesale",
        "manufacturing",
        "logistics",
        "service",
        "mixed",
        "unknown",
    ]
    rationale: str = Field(min_length=1, max_length=2000)
    source_ids: list[str]

    @model_validator(mode="after")
    def require_sources_for_known_model(self):
        if self.label != "unknown" and not self.source_ids:
            raise ValueError("A probable business model requires source references.")
        return self


class SolutionSuggestion(StrictModel):
    solution: Literal[
        "Odoo",
        "POS",
        "Inventory",
        "Manufacturing",
        "RFID",
        "IoT",
    ]
    rationale: str = Field(min_length=1, max_length=2000)
    source_ids: list[str] = Field(min_length=1)


class ProspectLLMResult(StrictModel):
    business_summary: EvidenceBoundStatement
    business_model: BusinessModelAssessment
    relevant_processes: list[EvidenceBoundStatement]
    potential_pain_points: list[EvidenceBoundStatement]
    solutions: list[SolutionSuggestion]
    verified_fact_source_ids: list[str]
    hypotheses: list[EvidenceBoundStatement]
    first_contact_questions: list[str] = Field(min_length=1, max_length=10)
    confidence: Literal["low", "medium", "high"]
    confidence_reason: EvidenceBoundStatement
    human_recommendation: Literal[
        "prioritize_human_review",
        "request_more_evidence",
        "not_a_fit",
    ]
    missing_information: list[str]
