import hashlib
import re
from dataclasses import asdict, dataclass
from datetime import datetime
from urllib.parse import urlsplit

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from apps.audit.models import AgentRun
from apps.campaigns.models import Campaign
from apps.companies.models import Company
from apps.discovery.models import (
    DiscoveryCandidate,
    DiscoveryPilotUsage,
)
from apps.discovery.opportunities import assess_commercial_potential
from apps.discovery.pilot_limits import lock_website_pilot_budget
from apps.discovery.retention import (
    WEBSITE_CANDIDATE_RETENTION_CATEGORIES,
    get_approved_policy,
    retention_expiry,
)
from apps.discovery.website_enrichment import EnrichmentFact

_RETAIL_ACTIVITY = re.compile(
    r"\b(?:games?|jeux|jouets?|toys?|antiquit[eé]s?|antiques?|"
    r"clothing|apparel|footwear|chaussures|furniture|meubles)\b",
    re.IGNORECASE,
)
_INDUSTRY_ACTIVITY = re.compile(
    r"\b(?:bois|wood|timber|fabrication|manufacturing|manufacturer|"
    r"production|logistics|logistique|warehouse|entrep[oô]t|"
    r"distribution|distributeur|wholesale|grossiste)\b",
    re.IGNORECASE,
)
_FACT_CATEGORIES = frozenset({"company_name", "operations", "product_service"})
_CAMPAIGN_ORDER = ("retail", "odoo", "industry")
_FIT_SCORE_BONUS = 10
_ASSESSMENT_VERSION = "s2p10-v1"


@dataclass(frozen=True)
class ProspectAssessment:
    fit_score: int
    campaign_scores: dict[str, int]
    best_campaign: str
    intent_score: int | None
    intent_status: str
    qualification_status: str
    independent_evidence: bool
    observed_facts: tuple[dict[str, str], ...]
    evidence: tuple[dict[str, str], ...]
    intent_evidence: tuple[dict[str, str], ...]
    products_potentially_relevant: tuple[str, ...]
    hypotheses: tuple[str, ...]
    confidence: str
    missing_information: tuple[str, ...]
    recommended_human_action: str
    llm_review_context: dict[str, object]
    reasons: tuple[str, ...]

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


def assess_prospect(
    *,
    nace_codes: list[str] | tuple[str, ...],
    facts: tuple[EnrichmentFact, ...],
    page_statuses: tuple[object, ...],
    opportunity_signals: tuple[dict[str, object], ...],
    threshold: int | None = None,
) -> ProspectAssessment:
    threshold = (
        settings.DISCOVERY_FIT_SCORE_THRESHOLD if threshold is None else threshold
    )
    if (
        isinstance(threshold, bool)
        or not isinstance(threshold, int)
        or not 0 <= threshold <= 100
    ):
        raise ValueError("Fit score threshold must be an integer between 0 and 100.")

    base = assess_commercial_potential(nace_codes, facts)
    observed_facts = _observed_facts(facts)
    evidence: list[dict[str, str]] = []
    evidence_campaigns: set[str] = set()
    for fact in facts:
        if fact.category not in _FACT_CATEGORIES or not fact.source_url.strip():
            continue
        excerpt = fact.excerpt.strip() or fact.value.strip()
        if not excerpt:
            continue
        retail_match = bool(_RETAIL_ACTIVITY.search(excerpt))
        industry_match = bool(_INDUSTRY_ACTIVITY.search(excerpt))
        if not retail_match and not industry_match:
            continue
        evidence.append(
            {
                "category": fact.category,
                "excerpt": excerpt[:1000],
                "source_url": fact.source_url,
                "verification_status": fact.verification_status,
            }
        )
        if retail_match:
            evidence_campaigns.update(("retail", "odoo"))
        if industry_match:
            evidence_campaigns.update(("industry", "odoo"))

    campaign_scores = dict(base.campaign_scores)
    for campaign in evidence_campaigns:
        if campaign_scores.get(campaign, 0) > 0:
            campaign_scores[campaign] = min(
                100, campaign_scores[campaign] + _FIT_SCORE_BONUS
            )
    best_campaign = max(
        _CAMPAIGN_ORDER,
        key=lambda campaign: (
            campaign_scores.get(campaign, 0),
            -_CAMPAIGN_ORDER.index(campaign),
        ),
    )
    fit_score = campaign_scores.get(best_campaign, 0)
    independent_evidence = bool(evidence)

    recognized_signals = [
        signal
        for signal in opportunity_signals
        if signal.get("status") in {"created", "duplicate"}
        and signal.get("opportunity_type")
    ]
    intent_evidence = tuple(
        {
            "category": "opportunity_signal",
            "excerpt": str(signal.get("observed_fact", ""))[:1000],
            "source_url": str(signal.get("source_url", "")),
        }
        for signal in recognized_signals
        if str(signal.get("observed_fact", "")).strip()
        and _is_http_url(str(signal.get("source_url", "")))
    )
    if recognized_signals:
        intent_score: int | None = max(
            85 if signal.get("expressed_need") else 70 for signal in recognized_signals
        )
        intent_status = "observed"
    else:
        intent_score = None
        intent_status = (
            "not_observed"
            if any(_is_successful_page(status) for status in page_statuses)
            else "unknown"
        )

    if fit_score >= threshold and independent_evidence:
        qualification_status = (
            "qualified_opportunity" if intent_status == "observed" else "qualified_fit"
        )
    else:
        qualification_status = "insufficient_evidence"

    solutions = _solutions_for_campaign(best_campaign, nace_codes, facts)
    evidence_urls = {item["source_url"] for item in evidence}
    evidence_categories = {item["category"] for item in evidence}
    confidence = (
        "high"
        if len(evidence_urls) >= 2 and len(evidence_categories) >= 2
        else "medium"
        if independent_evidence
        else "low"
    )
    missing_information = [
        "Company size and employee count are unknown.",
        "Number of stores, sites, warehouses, or production locations is unknown.",
        "Current ERP, POS, inventory, and traceability systems are unknown.",
        "No purchase intention should be inferred from fit alone.",
    ]
    if intent_status == "unknown":
        missing_information.append(
            "The public-site consultation failed; current website information "
            "is unknown."
        )

    reasons = list(base.reasons)
    if independent_evidence:
        reasons.append(
            "Specific public-site activity facts independently corroborate the "
            "BCE sector."
        )
        if fit_score >= threshold:
            reasons.append(f"Fit score meets the initial {threshold}/100 threshold.")
    else:
        reasons.append(
            "No specific public-site activity fact corroborates the BCE sector; "
            "NACE alone is insufficient."
        )
    if intent_status == "observed":
        reasons.append("A persisted, rule-matched opportunity signal was observed.")
    elif intent_status == "not_observed":
        reasons.append(
            "No opportunity signal was found in the pages consulted; this is not "
            "evidence that no need exists."
        )
    else:
        reasons.append("Intent is unknown because no page was successfully consulted.")

    hypotheses = tuple(
        f"{solution} could be relevant to the observed business activity; "
        "this is a hypothesis, not a confirmed need."
        for solution in solutions
    )
    human_action = (
        "Review the cited evidence and validate operational processes before "
        "treating this as a sales-qualified prospect."
        if qualification_status != "insufficient_evidence"
        else (
            "Seek stronger independent evidence before creating or prioritizing "
            "a prospect."
        )
    )
    review_context = {
        "task": (
            "Suggest possible business needs, Hive Lab solutions, discovery "
            "questions, and additional public information to seek."
        ),
        "facts": list(observed_facts),
        "fit_evidence": list(evidence),
        "intent_evidence": list(intent_evidence),
        "intent_status": intent_status,
        "products_potentially_relevant": list(solutions),
        "missing_information": missing_information,
        "response_schema": {
            "possible_business_needs": "list of cited hypotheses",
            "hive_lab_solutions": "list of cited suggestions",
            "questions_to_ask": "list of questions for human review",
            "additional_information_to_research": "list of public facts to verify",
        },
        "guardrails": [
            "Do not infer purchase intent, company size, locations, or software use.",
            "Keep observed facts separate from commercial hypotheses.",
            "Cite each suggestion to persisted facts and source URLs.",
        ],
    }
    return ProspectAssessment(
        fit_score=fit_score,
        campaign_scores=campaign_scores,
        best_campaign=best_campaign,
        intent_score=intent_score,
        intent_status=intent_status,
        qualification_status=qualification_status,
        independent_evidence=independent_evidence,
        observed_facts=observed_facts,
        evidence=tuple(evidence),
        intent_evidence=intent_evidence,
        products_potentially_relevant=tuple(solutions),
        hypotheses=hypotheses,
        confidence=confidence,
        missing_information=tuple(missing_information),
        recommended_human_action=human_action,
        llm_review_context=review_context,
        reasons=tuple(reasons),
    )


@transaction.atomic
def reassess_completed_run(
    run: AgentRun,
    *,
    apply: bool,
    threshold: int | None = None,
    skip_existing_companies: bool = False,
) -> dict[str, object]:
    if run.status != AgentRun.Status.COMPLETED:
        raise ValueError("Only a completed discovery run can be reassessed.")
    diagnostics = run.result_data.get("company_diagnostics")
    if not isinstance(diagnostics, list) or not diagnostics:
        raise ValueError("The run has no persisted company diagnostics to reassess.")

    results: list[dict[str, object]] = []
    candidates_created: list[str] = []
    candidate_count = DiscoveryCandidate.objects.filter(agent_run=run).count()
    candidates_eligible = 0
    retention_policy = None
    candidate_limit = min(settings.DISCOVERY_PILOT_MAX_CANDIDATES, 15)
    evaluated_at = timezone.now()

    for diagnostic in diagnostics:
        if not isinstance(diagnostic, dict):
            continue
        pages = diagnostic.get("pages", [])
        pages = pages if isinstance(pages, list) else []
        facts = _diagnostic_facts(diagnostic, pages)
        statuses = tuple(page.get("http_status") for page in pages)
        signals = diagnostic.get("opportunity_signals", [])
        signals = tuple(signal for signal in signals if isinstance(signal, dict))
        codes = diagnostic.get("nace_codes", [])
        codes = [str(code) for code in codes] if isinstance(codes, list) else []
        assessment = assess_prospect(
            nace_codes=codes,
            facts=facts,
            page_statuses=statuses,
            opportunity_signals=signals,
            threshold=threshold,
        )
        identity_ambiguous = any(
            isinstance(page, dict)
            and isinstance(page.get("identity"), dict)
            and (
                page["identity"].get("status") == "ambiguous"
                or page["identity"].get("bce_conflict")
            )
            for page in pages
        )
        company = None if identity_ambiguous else _company_for_diagnostic(diagnostic)
        payload = assessment.to_dict()
        payload["assessment_version"] = _ASSESSMENT_VERSION
        payload["evaluated_at"] = evaluated_at.isoformat()
        payload["bce_company_name"] = company.name if company else ""
        payload["bce_region"] = company.region if company else ""
        payload["website_location_evidence"] = _website_locations(facts)
        payload["location_conflict"] = _location_conflict(
            company.region if company else "",
            payload["website_location_evidence"],
        )
        if identity_ambiguous:
            payload["qualification_status"] = "insufficient_evidence"
            payload["reasons"] = [
                *assessment.reasons,
                "A consulted page has an ambiguous company identity; "
                "human review is required before qualification.",
            ]
        elif company is None:
            payload["qualification_status"] = "insufficient_evidence"
            payload["reasons"] = [
                *assessment.reasons,
                "No exact BCE company match was available for the persisted number.",
            ]
        diagnostic["s2p10_qualification"] = payload

        candidate_id = ""
        if company is not None and assessment.qualification_status in {
            "qualified_fit",
            "qualified_opportunity",
        }:
            campaign = Campaign.objects.filter(
                segment=assessment.best_campaign,
                enabled=True,
            ).first()
            if campaign is None:
                payload["qualification_status"] = "insufficient_evidence"
                payload["reasons"] = [
                    *assessment.reasons,
                    "The best-fit campaign is not enabled.",
                ]
            else:
                candidates_eligible += 1
                existing_candidate = (
                    DiscoveryCandidate.objects.filter(matched_company=company)
                    .exclude(agent_run=run)
                    .exists()
                    if skip_existing_companies
                    else False
                )
                if existing_candidate:
                    payload["candidate_skipped_existing_company"] = True
                    payload["reasons"] = [
                        *payload["reasons"],
                        "A candidate for this company already exists in another run.",
                    ]
                elif apply and candidate_count < candidate_limit:
                    if retention_policy is None:
                        retention_policy = get_approved_policy(
                            "website", WEBSITE_CANDIDATE_RETENTION_CATEGORIES
                        )
                    candidate, created = _get_or_create_candidate(
                        run=run,
                        company=company,
                        campaign=campaign,
                        assessment=assessment,
                        facts=facts,
                        evaluated_at=evaluated_at,
                        retention_policy=retention_policy,
                    )
                    candidate_id = str(candidate.pk)
                    if created:
                        candidate_count += 1
                        candidates_created.append(candidate_id)
                elif apply:
                    payload["candidate_limit_reached"] = True
        payload["candidate_id"] = candidate_id
        results.append(
            {
                "name": company.name if company else diagnostic.get("name", ""),
                "enterprise_number": diagnostic.get("enterprise_number", ""),
                "region": company.region if company else diagnostic.get("region", ""),
                **payload,
            }
        )

    results.sort(
        key=lambda item: (
            -int(item.get("fit_score", 0)),
            str(item.get("name", "")).casefold(),
        )
    )
    report = {
        "assessment_version": _ASSESSMENT_VERSION,
        "threshold": (
            settings.DISCOVERY_FIT_SCORE_THRESHOLD if threshold is None else threshold
        ),
        "evaluated_at": evaluated_at.isoformat(),
        "companies_evaluated": len(results),
        "candidates_eligible": candidates_eligible,
        "candidate_ids": [
            str(candidate_id)
            for candidate_id in DiscoveryCandidate.objects.filter(
                agent_run=run,
                source_key="persisted-website-facts",
            ).values_list("pk", flat=True)
        ]
        if apply
        else [],
        "candidates_created": candidates_created,
        "results": results,
    }
    if apply:
        run.result_data["s2p10_reassessment"] = report
        run.save(update_fields=["result_data"])
    return report


def _diagnostic_facts(
    diagnostic: dict[str, object],
    pages: list[dict[str, object]],
) -> tuple[EnrichmentFact, ...]:
    company_id = str(diagnostic.get("enterprise_number", ""))
    facts: list[EnrichmentFact] = []
    for page in pages:
        if not isinstance(page, dict):
            continue
        page_facts = page.get("facts_detected", [])
        if not isinstance(page_facts, list):
            continue
        for item in page_facts:
            if not isinstance(item, dict):
                continue
            facts.append(
                EnrichmentFact(
                    company_id=company_id,
                    category=str(item.get("category", "")),
                    value=str(item.get("value", "")),
                    source_url=str(item.get("source_url", "")),
                    excerpt=str(item.get("excerpt", "")),
                    verification_status=str(
                        item.get("verification_status", "unverified")
                    ),
                )
            )
    return tuple(facts)


def _observed_facts(
    facts: tuple[EnrichmentFact, ...],
) -> tuple[dict[str, str], ...]:
    unique_facts: dict[tuple[str, str, str], dict[str, str]] = {}
    for fact in facts:
        excerpt = fact.excerpt.strip()
        source_url = fact.source_url.strip()
        if not excerpt or not _is_http_url(source_url):
            continue
        key = (fact.category, excerpt, source_url)
        unique_facts[key] = {
            "category": fact.category,
            "excerpt": excerpt[:1000],
            "source_url": source_url,
            "verification_status": fact.verification_status,
        }
    return tuple(unique_facts.values())


def _company_for_diagnostic(diagnostic: dict[str, object]) -> Company | None:
    enterprise_number = str(diagnostic.get("enterprise_number", "")).strip()
    if not re.fullmatch(r"\d{10}", enterprise_number):
        return None
    return Company.objects.filter(enterprise_number=enterprise_number).first()


def _website_locations(facts: tuple[EnrichmentFact, ...]) -> list[str]:
    return sorted(
        {
            fact.excerpt.strip()
            for fact in facts
            if fact.category == "location" and fact.excerpt.strip()
        }
    )


def _location_conflict(bce_region: str, website_locations: list[str]) -> bool:
    region = bce_region.casefold()
    text = " ".join(website_locations).casefold()
    return bool(
        (region == "wallonia" and re.search(r"\bbruxelles\b|\bbrussels\b", text))
        or (
            region == "brussels"
            and re.search(
                r"\bli[eè]ge\b|\bnamur\b|\bcharleroi\b|\bmons\b|\bwavre\b|\barlon\b",
                text,
            )
        )
    )


def _is_successful_page(status: object) -> bool:
    return status == 200 or status == "200"


def _solutions_for_campaign(
    campaign: str,
    nace_codes: list[str] | tuple[str, ...],
    facts: tuple[EnrichmentFact, ...],
) -> list[str]:
    if campaign == "retail":
        return ["Odoo POS", "Odoo Inventory"]
    if campaign == "industry":
        return ["Odoo Manufacturing", "Odoo Inventory"]
    normalized_codes = {
        re.sub(r"\D", "", str(code))[:2]
        for code in nace_codes
        if re.sub(r"\D", "", str(code))
    }
    if re.search(
        r"\b(?:wholesale|grossiste|distribution)\b",
        " ".join(fact.excerpt for fact in facts),
        re.IGNORECASE,
    ):
        return ["Odoo Sales", "Odoo Inventory"]
    if normalized_codes & {f"{value:02d}" for value in range(10, 34)}:
        return ["Odoo Manufacturing", "Odoo Inventory"]
    return ["Odoo Sales", "Odoo Inventory"]


def _get_or_create_candidate(
    *,
    run: AgentRun,
    company: Company,
    campaign: Campaign,
    assessment: ProspectAssessment,
    facts: tuple[EnrichmentFact, ...],
    evaluated_at: datetime,
    retention_policy,
    assessment_version: str = _ASSESSMENT_VERSION,
    evidence_run: AgentRun | None = None,
) -> tuple[DiscoveryCandidate, bool]:
    evidence = [*assessment.evidence, *assessment.intent_evidence]
    source_url = next(
        (item["source_url"] for item in evidence if _is_http_url(item["source_url"])),
        "",
    )
    if not source_url:
        raise ValidationError("Qualified candidates require a persisted source URL.")
    observed_fact = "\n".join(
        f"{item['excerpt']} [source: {item['source_url']}]" for item in evidence
    )[:4000]
    if not observed_fact:
        raise ValidationError("Qualified candidates require persisted evidence.")

    website_locations = [
        {
            "excerpt": fact.excerpt.strip(),
            "source_url": fact.source_url,
        }
        for fact in facts
        if fact.category == "location"
        and fact.excerpt.strip()
        and _is_http_url(fact.source_url)
    ]
    fingerprint = hashlib.sha256(
        "|".join(
            (
                assessment_version,
                str(run.pk),
                str(company.pk),
                campaign.segment,
                source_url,
                observed_fact,
            )
        ).encode()
    ).hexdigest()
    origin = evidence_run or run
    discovered_at = (
        origin.started_at or origin.created_at or evaluated_at
        if evidence_run is not None
        else evaluated_at
    )
    simulation = bool(run.input_data.get("simulation"))
    expiry = (
        None
        if simulation
        else retention_expiry(
            retention_policy,
            WEBSITE_CANDIDATE_RETENTION_CATEGORIES,
            start=discovered_at,
        )
    )
    if evidence_run is not None and expiry is not None and expiry <= evaluated_at:
        raise ValidationError("The persisted website evidence has expired.")
    defaults = {
        "agent_run": run,
        "campaign": campaign,
        "source_key": (
            "simulated-persisted-website-facts"
            if simulation
            else "persisted-website-facts"
        ),
        "source_external_id": f"{run.pk}:{company.pk}:{campaign.segment}",
        "source_url": source_url,
        "source_domain": urlsplit(source_url).hostname or "",
        "source_record": None,
        "title": company.name,
        "excerpt": "",
        "opportunity_type": assessment.qualification_status,
        "observed_fact": observed_fact,
        "expressed_need": "",
        "commercial_hypothesis": " ".join(assessment.hypotheses),
        "proposed_name": company.name,
        "proposed_enterprise_number": company.enterprise_number or "",
        "proposed_location": company.region,
        "proposed_company_domain": company.domain,
        "region": company.region,
        "discovered_at": discovered_at,
        "retention_expires_at": expiry,
        "review_status": DiscoveryCandidate.ReviewStatus.PENDING,
        "relevance_status": DiscoveryCandidate.RelevanceStatus.UNREVIEWED,
        "matched_company": company,
        "match_reason": (
            "Synthetic company and synthetic website."
            if simulation
            else "Matched to the BCE company by its exact persisted enterprise number."
        ),
        "provenance_metadata": {
            "assessment_version": assessment_version,
            "simulation": simulation,
            "source": (
                "persisted_website_facts"
                if evidence_run is not None
                else "persisted_s2p09_facts"
            ),
            "source_run_id": str(origin.pk),
            "source_urls": sorted({item["source_url"] for item in evidence}),
            "bce_region": company.region,
            "website_location_evidence": website_locations,
            "location_conflict": _location_conflict(
                company.region,
                [item["excerpt"] for item in website_locations],
            ),
            "fit_score": assessment.fit_score,
            "intent_score": assessment.intent_score,
            "intent_status": assessment.intent_status,
            "qualification_status": assessment.qualification_status,
            "confidence": assessment.confidence,
            "qualification": {
                "fit_score": assessment.fit_score,
                "intent_score": assessment.intent_score,
                "intent_status": assessment.intent_status,
                "qualification_status": assessment.qualification_status,
                "evidence": list(assessment.evidence),
                "intent_evidence": list(assessment.intent_evidence),
                "hypotheses": list(assessment.hypotheses),
                "missing_information": list(assessment.missing_information),
                "recommended_human_action": assessment.recommended_human_action,
            },
            "local_prototype": True,
        },
        "fingerprint": fingerprint,
    }
    candidate, created = DiscoveryCandidate.objects.get_or_create(
        fingerprint=fingerprint,
        defaults=defaults,
    )
    if created:
        candidate.full_clean()
    elif (
        candidate.review_status == DiscoveryCandidate.ReviewStatus.PENDING
        and candidate.provenance_metadata.get("assessment_version")
        == assessment_version
    ):
        provenance_metadata = dict(defaults["provenance_metadata"])
        if candidate.provenance_metadata.get("pilot_candidate_counted"):
            provenance_metadata["pilot_candidate_counted"] = True
        candidate.provenance_metadata = provenance_metadata
        candidate.save(update_fields=["provenance_metadata", "updated_at"])
    _account_candidate_retention(run, candidate)
    return candidate, created


def _account_candidate_retention(
    run: AgentRun,
    candidate: DiscoveryCandidate,
) -> None:
    metadata = dict(candidate.provenance_metadata)
    if metadata.get("pilot_candidate_counted"):
        return

    DiscoveryPilotUsage.objects.get_or_create(agent_run=run)
    usage = DiscoveryPilotUsage.objects.select_for_update().get(agent_run=run)
    usage.candidates_retained += 1
    usage.save(update_fields=["candidates_retained", "updated_at"])

    if not run.input_data.get("simulation", False):
        budget_key = run.input_data.get("website_budget_key")
        if not budget_key:
            raise ValueError("The completed run has no website budget key.")
        budget = lock_website_pilot_budget(str(budget_key))
        budget.candidates_retained += 1
        budget.save(update_fields=["candidates_retained", "updated_at"])

    metadata["pilot_candidate_counted"] = True
    candidate.provenance_metadata = metadata
    candidate.save(update_fields=["provenance_metadata", "updated_at"])


def _is_http_url(value: str) -> bool:
    parsed = urlsplit(value)
    return parsed.scheme in {"http", "https"} and bool(parsed.hostname)
