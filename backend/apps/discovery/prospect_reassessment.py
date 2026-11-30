import json
from dataclasses import replace
from urllib.parse import urlsplit

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from apps.audit.models import AgentRun
from apps.campaigns.models import Campaign
from apps.companies.models import Company
from apps.discovery.commercial_evidence import operational_evidence
from apps.discovery.models import DiscoveryCandidate, WebsitePilotBudget
from apps.discovery.opportunities import assess_commercial_potential
from apps.discovery.pilot_limits import (
    lock_website_pilot_budget,
    website_pilot_global_limits,
)
from apps.discovery.prospect_qualification import (
    _company_for_diagnostic,
    _diagnostic_facts,
    _get_or_create_candidate,
    _solutions_for_campaign,
    assess_prospect,
)
from apps.discovery.retention import (
    WEBSITE_CANDIDATE_RETENTION_CATEGORIES,
    get_approved_policy,
)
from apps.discovery.services import normalize_domain

ASSESSMENT_VERSION = "s2p14-v1"


def assess_requalification(diagnostic: dict, threshold: int, *, simulated_company=None):
    pages = diagnostic.get("pages", [])
    pages = [page for page in pages if isinstance(page, dict)]
    facts = _diagnostic_facts(diagnostic, pages)
    codes = diagnostic.get("nace_codes", [])
    signals = diagnostic.get("opportunity_signals", [])
    original = assess_prospect(
        nace_codes=codes if isinstance(codes, list) else [],
        facts=facts,
        page_statuses=tuple(page.get("http_status") for page in pages),
        opportunity_signals=tuple(item for item in signals if isinstance(item, dict)),
        threshold=threshold,
    )
    evidence = operational_evidence(facts)
    dimensions = sorted({item["dimension"] for item in evidence})
    sector_baseline = assess_commercial_potential(
        codes if isinstance(codes, list) else [], ()
    )
    campaign_fit = sector_baseline.components[0]["points_by_campaign"]
    sector_fit = 45 if any(campaign_fit.values()) else 0
    operation_points = min(30, 15 + 5 * (len(dimensions) - 1)) if evidence else 0
    quality_points = 5 if evidence else 0
    score = min(100, sector_fit + operation_points + quality_points)
    ambiguous = any(
        isinstance(page.get("identity"), dict)
        and (
            page["identity"].get("status") == "ambiguous"
            or page["identity"].get("bce_conflict")
        )
        for page in pages
    )
    company = simulated_company or _company_for_diagnostic(diagnostic)
    if ambiguous and company is None:
        domain = normalize_domain(
            urlsplit(str(diagnostic.get("website", ""))).hostname or ""
        )
        matches = list(Company.objects.filter(domain=domain, is_active=True)[:2])
        company = matches[0] if len(matches) == 1 else None
    reasons = [
        "NACE provides sector context, not proof of actual operations.",
        f"Observed evidence dimensions: {', '.join(dimensions) or 'none'}.",
        "Website excerpts and their association with the BCE entity require review.",
    ]
    if ambiguous:
        reasons.append("Ambiguous page identity blocks qualification.")
    elif company is None:
        reasons.append("No exact persisted BCE company match.")
    elif not evidence:
        reasons.append("No sufficiently specific operational or commercial evidence.")
    elif score < threshold:
        reasons.append(f"Fit is below the {threshold}/100 threshold.")
    else:
        reasons.append(
            f"Fit meets the {threshold}/100 threshold with independent evidence."
        )
    qualified = bool(company and not ambiguous and evidence and score >= threshold)
    intent_status = (
        "unknown"
        if original.intent_status == "observed" and not original.intent_evidence
        else original.intent_status
    )
    status = (
        "qualified_opportunity"
        if qualified and intent_status == "observed"
        else "qualified_fit"
        if qualified
        else "insufficient_evidence"
    )
    confidence = "medium" if evidence and not ambiguous else "low"
    campaign_scores = {
        key: score if value > 0 else 0 for key, value in campaign_fit.items()
    }
    best_campaign = max(
        ("retail", "odoo", "industry"), key=lambda key: campaign_scores[key]
    )
    supported_facts = tuple(
        fact
        for fact in facts
        if any(
            item["excerpt"] == fact.excerpt.strip()[:1000]
            and item["source_url"] == fact.source_url
            for item in evidence
        )
    )
    solutions = _solutions_for_campaign(
        best_campaign, codes if isinstance(codes, list) else [], supported_facts
    )
    hypotheses = tuple(
        f"{solution} could be relevant; verify the actual process and need."
        for solution in solutions
    )
    missing_information = (
        "The BCE-to-website association requires human confirmation.",
        "Company size, current systems and purchasing intent are not established.",
        "Specific operational processes and location counts require confirmation.",
    )
    review_context = {
        **original.llm_review_context,
        "facts": evidence,
        "fit_evidence": evidence,
        "intent_evidence": list(original.intent_evidence),
        "intent_status": intent_status,
        "products_potentially_relevant": solutions,
        "missing_information": list(missing_information),
    }
    result = replace(
        original,
        fit_score=score,
        campaign_scores=campaign_scores,
        best_campaign=best_campaign,
        intent_status=intent_status,
        intent_score=original.intent_score if intent_status == "observed" else None,
        qualification_status=status,
        independent_evidence=bool(evidence),
        observed_facts=tuple(evidence),
        evidence=tuple(evidence),
        products_potentially_relevant=tuple(solutions),
        hypotheses=hypotheses,
        llm_review_context=review_context,
        confidence=confidence,
        reasons=tuple(reasons),
        recommended_human_action=(
            "Confirm the company identity and review the cited operations before "
            "considering a prospect."
            if qualified
            else "Resolve the identity or collect stronger independent evidence."
        ),
        missing_information=missing_information,
    )
    return (
        result,
        facts,
        company,
        ambiguous,
        {
            "sector_fit": sector_fit,
            "observed_operations": operation_points,
            "evidence_quality": quality_points,
            "evidence_dimensions": dimensions,
        },
    )


@transaction.atomic
def reassess_separately(
    source_run: AgentRun, *, apply: bool, threshold: int | None = None
):
    threshold = (
        settings.DISCOVERY_FIT_SCORE_THRESHOLD if threshold is None else threshold
    )
    if (
        isinstance(threshold, bool)
        or not isinstance(threshold, int)
        or not 0 <= threshold <= 100
    ):
        raise ValueError("Fit score threshold must be an integer between 0 and 100.")
    source_run = AgentRun.objects.select_for_update().get(pk=source_run.pk)
    if source_run.status != AgentRun.Status.COMPLETED:
        raise ValueError("A completed source run is required.")
    diagnostics = source_run.result_data.get("company_diagnostics")
    if not isinstance(diagnostics, list) or not diagnostics:
        raise ValueError("The source run has no company diagnostics.")
    existing = AgentRun.objects.filter(
        workflow_type="prospect_reassessment",
        input_data__source_run_id=str(source_run.pk),
        input_data__assessment_version=ASSESSMENT_VERSION,
        input_data__threshold=threshold,
    ).first()
    if existing is not None:
        if existing.status != AgentRun.Status.COMPLETED:
            raise ValueError(
                "An incomplete reassessment already exists; inspect it first."
            )
        return existing.result_data

    now = timezone.now()
    run = None
    if apply:
        budget_key = source_run.input_data.get("website_budget_key")
        if not budget_key:
            raise ValueError("The source run has no website budget key.")
        run = AgentRun.objects.create(
            workflow_type="prospect_reassessment",
            status=AgentRun.Status.RUNNING,
            started_at=now,
            input_data={
                "source_run_id": str(source_run.pk),
                "assessment_version": ASSESSMENT_VERSION,
                "threshold": threshold,
                "website_budget_key": budget_key,
                "simulation": bool(source_run.input_data.get("simulation")),
            },
        )
    results = []
    created_ids = []
    retention_policy = None
    for diagnostic in diagnostics:
        if not isinstance(diagnostic, dict):
            raise ValueError("A source diagnostic is malformed.")
        simulated_company = None
        if source_run.input_data.get("simulation"):
            simulated_company = Company.objects.filter(
                pk=diagnostic.get("simulated_company_id"), is_simulated=True
            ).first()
        assessment, facts, company, ambiguous, components = assess_requalification(
            diagnostic, threshold, simulated_company=simulated_company
        )
        prior = diagnostic.get("s2p10_qualification", {})
        prior = prior if isinstance(prior, dict) else {}
        if apply and company is not None:
            company = Company.objects.select_for_update().get(pk=company.pk)
        candidates = DiscoveryCandidate.objects.filter(matched_company=company)
        if (
            source_run.input_data.get("website_budget_key")
            == WebsitePilotBudget.Key.S2_P18
        ):
            candidates = candidates.filter(
                source_key__in=[
                    "persisted-website-facts",
                    "simulated-persisted-website-facts",
                ]
            )
        candidate = candidates.order_by("created_at").first() if company else None
        was_candidate = bool(candidate)
        eligible = assessment.qualification_status != "insufficient_evidence"
        if eligible and candidate is None and apply:
            campaign = Campaign.objects.filter(
                segment=assessment.best_campaign, enabled=True
            ).first()
            if campaign is None:
                raise ValueError("The selected campaign is not enabled.")
            if not run.input_data["simulation"]:
                budget = lock_website_pilot_budget(
                    str(run.input_data["website_budget_key"])
                )
                if (
                    budget.candidates_retained
                    >= website_pilot_global_limits(
                        str(run.input_data["website_budget_key"])
                    )[2]
                ):
                    raise ValueError(
                        "The original pilot candidate retention limit is reached."
                    )
            if retention_policy is None and not run.input_data["simulation"]:
                retention_policy = get_approved_policy(
                    "website", WEBSITE_CANDIDATE_RETENTION_CATEGORIES
                )
            candidate, created = _get_or_create_candidate(
                run=run,
                company=company,
                campaign=campaign,
                assessment=assessment,
                facts=facts,
                evaluated_at=now,
                retention_policy=retention_policy,
                assessment_version=ASSESSMENT_VERSION,
                evidence_run=source_run,
            )
            if created:
                created_ids.append(str(candidate.pk))
        results.append(
            {
                "name": company.name if company else diagnostic.get("name", ""),
                "enterprise_number": (
                    company.enterprise_number
                    if company
                    else diagnostic.get("enterprise_number", "")
                ),
                "region": company.region if company else diagnostic.get("region", ""),
                "website": diagnostic.get("website", ""),
                "identity_ambiguous": ambiguous,
                "initial_fit_score": prior.get("fit_score"),
                "initial_qualification_status": prior.get("qualification_status"),
                "candidate_before": was_candidate,
                "candidate_id": str(candidate.pk) if candidate else "",
                "candidate_created": bool(
                    candidate and str(candidate.pk) in created_ids
                ),
                "components": components,
                **assessment.to_dict(),
            }
        )
    report = {
        "source_run_id": str(source_run.pk),
        "reassessment_run_id": str(run.pk) if run else None,
        "assessment_version": ASSESSMENT_VERSION,
        "threshold": threshold,
        "evaluated_at": now.isoformat(),
        "candidates_created": created_ids,
        "results": results,
    }
    report = json.loads(json.dumps(report, ensure_ascii=False))
    if run:
        run.result_data = report
        run.status = AgentRun.Status.COMPLETED
        run.finished_at = timezone.now()
        run.save(update_fields=["result_data", "status", "finished_at"])
    return report
