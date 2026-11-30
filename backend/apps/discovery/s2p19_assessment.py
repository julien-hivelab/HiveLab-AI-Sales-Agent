"""Offline, company-level reassessment of persisted discovery diagnostics.

``campaigns`` is a nonempty iterable of campaign segments or Campaign instances.
Each apply creates a separate run; anchors are unique to source run, version and
company, regardless of the selected campaigns. Existing anchors are never changed.
"""

import hashlib
import re
from copy import deepcopy
from types import SimpleNamespace
from urllib.parse import urlsplit

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from apps.audit.models import AgentRun
from apps.campaigns.models import Campaign
from apps.companies.models import Company
from apps.discovery.commercial_evidence import operational_evidence
from apps.discovery.llm.service import AnalysisInputError, prepare_candidate
from apps.discovery.models import DiscoveryCandidate, DiscoveryPilotUsage, SourceRecord
from apps.discovery.opportunities import assess_commercial_potential
from apps.discovery.pilot_limits import (
    lock_website_pilot_budget,
    website_pilot_global_limits,
)
from apps.discovery.prospect_qualification import _diagnostic_facts
from apps.discovery.retention import get_approved_policy, retention_expiry

ASSESSMENT_VERSION = "s2p19-v1"
_RETENTION_CATEGORIES = ("source_records", "facts", "signals", "signal_evidence")


def _selected_campaigns(campaigns):
    if isinstance(campaigns, (str, bytes)):
        raise ValueError("Select campaigns as an iterable of segments or Campaigns.")
    try:
        selected = list(campaigns)
    except TypeError as exc:
        raise ValueError("Select at least one enabled campaign.") from exc
    segments = [
        item.segment if isinstance(item, Campaign) else item for item in selected
    ]
    if not segments or any(not isinstance(item, str) for item in segments):
        raise ValueError("Select at least one enabled campaign by segment.")
    if len(set(segments)) != len(segments):
        raise ValueError("Campaign segments must be unique.")
    found = list(
        Campaign.objects.filter(segment__in=segments, enabled=True).order_by("segment")
    )
    if {campaign.segment for campaign in found} != set(segments):
        raise ValueError("Every selected campaign must exist and be enabled.")
    return found


def _http_url(value):
    try:
        parsed = urlsplit(value)
        return parsed.scheme in {"http", "https"} and bool(parsed.hostname)
    except ValueError:
        return False


def _opportunity_evidence(diagnostics):
    evidence = []
    seen = set()
    for diagnostic in diagnostics:
        signals = diagnostic.get("opportunity_signals", [])
        if not isinstance(signals, list):
            continue
        for signal in signals:
            if not isinstance(signal, dict):
                continue
            url = signal.get("source_url")
            excerpt = signal.get("observed_fact")
            if (
                signal.get("status") not in {"created", "duplicate"}
                or not signal.get("opportunity_type")
                or not isinstance(url, str)
                or not _http_url(url)
                or not isinstance(excerpt, str)
                or not excerpt.strip()
            ):
                continue
            key = (
                url,
                excerpt,
                str(signal.get("campaign", "")),
                str(signal["opportunity_type"]),
                signal.get("expressed_need") is True,
            )
            if key not in seen:
                seen.add(key)
                evidence.append(
                    {
                        "category": "opportunity_signal",
                        "excerpt": excerpt.strip()[:1000],
                        "source_url": url,
                        "campaign": str(signal.get("campaign", "")),
                        "opportunity_type": str(signal["opportunity_type"]),
                        "expressed_need": signal.get("expressed_need") is True,
                    }
                )
    return evidence


def _groups(diagnostics, simulation):
    groups = {}
    for index, diagnostic in enumerate(diagnostics):
        if not isinstance(diagnostic, dict):
            raise ValueError("A source diagnostic is malformed.")
        number = diagnostic.get("enterprise_number")
        simulated_id = diagnostic.get("simulated_company_id")
        key = (
            ("simulated", str(simulated_id))
            if simulation and simulated_id
            else ("number", str(number))
            if not simulation
            and isinstance(number, str)
            and re.fullmatch(r"\d{10}", number)
            else ("unmatched", index)
        )
        groups.setdefault(key, []).append((index, diagnostic))
    return groups


def _company(key, simulation):
    if simulation and key[0] == "simulated":
        try:
            return Company.objects.filter(pk=key[1], is_simulated=True).first()
        except (ValueError, TypeError, ValidationError):
            return None
    if not simulation and key[0] == "number":
        return Company.objects.filter(
            enterprise_number=key[1], is_simulated=False
        ).first()
    return None


def _filtered_website_facts(diagnostics, company):
    if not company:
        return []
    facts = {}
    for diagnostic in diagnostics:
        evidence_run = SimpleNamespace(
            result_data={"company_diagnostics": [diagnostic]}
        )
        try:
            prepared = prepare_candidate(
                SimpleNamespace(matched_company=company, agent_run=evidence_run),
                evidence_run=evidence_run,
                include_nace_codes=False,
                include_full_excerpts=True,
            )
        except AnalysisInputError:
            continue
        for item in prepared.sources.values():
            if (
                item.get("kind") != "website_fact"
                or item.get("category") == "company_name"
            ):
                continue
            facts[(item["excerpt"], item["source_url"])] = {
                "dimension": "website_fact",
                "category": item["category"],
                "excerpt": item["excerpt"],
                "source_url": item["source_url"],
                "verification_status": item["verification_status"],
            }
    return list(facts.values())


def _evaluate(diagnostics, company, campaigns, website_facts):
    pages = [
        page
        for diagnostic in diagnostics
        for page in (
            diagnostic.get("pages") if isinstance(diagnostic.get("pages"), list) else []
        )
        if isinstance(page, dict)
    ]
    number = (
        company.enterprise_number
        if company
        else diagnostics[0].get("enterprise_number", "")
    )
    ambiguous = any(
        isinstance(page.get("identity"), dict)
        and (
            page["identity"].get("status") == "ambiguous"
            or page["identity"].get("bce_conflict")
            or (
                number
                and page["identity"].get("page_enterprise_number")
                and str(page["identity"]["page_enterprise_number"]) != number
            )
        )
        for page in pages
    )
    facts = operational_evidence(_diagnostic_facts(diagnostics[0], pages))
    fact_keys = {(item["excerpt"], item["source_url"]) for item in facts}
    facts.extend(
        item
        for item in website_facts
        if (item["excerpt"], item["source_url"]) not in fact_keys
    )
    opportunity_evidence = _opportunity_evidence(diagnostics)
    intent_evidence = [item for item in opportunity_evidence if item["expressed_need"]]
    quality = (
        "ambiguous"
        if ambiguous
        else "sufficient"
        if facts or opportunity_evidence
        else "insufficient"
    )
    if ambiguous:
        intent_status = "unknown"
    elif intent_evidence:
        intent_status = "observed"
    elif any(page.get("http_status") in (200, "200") for page in pages):
        intent_status = "not_observed"
    else:
        intent_status = "unknown"
    codes = sorted(
        {
            str(code)
            for diagnostic in diagnostics
            for code in (
                diagnostic.get("nace_codes")
                if isinstance(diagnostic.get("nace_codes"), list)
                else []
            )
            if isinstance(code, (str, int)) and not isinstance(code, bool)
        }
    )
    sector_fits = assess_commercial_potential(codes, ()).components[0][
        "points_by_campaign"
    ]
    assessments = []
    for campaign in campaigns:
        relevant_signals = [
            item
            for item in opportunity_evidence
            if item["campaign"] == campaign.segment
        ]
        relevant_intent = [
            item for item in intent_evidence if item["campaign"] == campaign.segment
        ]
        sector = bool(sector_fits.get(campaign.segment))
        if not ambiguous and ((sector and facts) or relevant_signals):
            potential = "to_examine"
        elif sector:
            potential = "sector_lead"
        else:
            potential = "unknown"
        reasons = [
            "NACE is sector context, not evidence of purchasing intent."
            if sector
            else "No campaign-specific sector match is established."
        ]
        if ambiguous:
            reasons.append("Ambiguous identity blocks company qualification.")
        assessments.append(
            {
                "campaign_id": str(campaign.pk),
                "segment": campaign.segment,
                "potential": potential,
                "supporting_facts": facts if sector else [],
                "opportunity_evidence": relevant_signals,
                "intent_evidence": relevant_intent,
                "reasons": reasons,
            }
        )
    reasons = []
    if ambiguous:
        reasons.append("Ambiguous or conflicting page identity blocks an anchor.")
    if company is None:
        reasons.append("No exact persisted company match.")
    if not facts and not opportunity_evidence:
        reasons.append("No usable cited website or opportunity evidence.")
    if intent_evidence:
        reasons.append("An expressed need is a signal, not confirmed purchase intent.")
    if not reasons:
        reasons.append("Cited evidence and company identity require human review.")
    return (
        {
            "enterprise_number": number or "",
            "campaign_assessments": assessments,
            "evidence_quality": quality,
            "intent_status": intent_status,
            "intent_evidence": intent_evidence,
            "opportunity_evidence": opportunity_evidence,
            "reasons": reasons,
            "candidate_id": None,
            "has_exploitable_website_fact": False,
            "analysis_eligible": False,
        },
        facts,
        opportunity_evidence,
        ambiguous,
    )


def _retained_group(group, company, policy, source_expiry, now):
    urls = set()
    for diagnostic in group:
        pages = diagnostic.get("pages", [])
        if isinstance(pages, list):
            for page in pages:
                if isinstance(page, dict) and isinstance(
                    page.get("facts_detected"), list
                ):
                    urls.update(
                        str(item.get("source_url", ""))
                        for item in page["facts_detected"]
                        if isinstance(item, dict)
                    )
        signals = diagnostic.get("opportunity_signals", [])
        if isinstance(signals, list):
            urls.update(
                str(item.get("source_url", ""))
                for item in signals
                if isinstance(item, dict)
            )
    expiry_by_url = {}
    if company and urls:
        for record in SourceRecord.objects.filter(
            company=company, source__source_type="website", url__in=urls
        ):
            record_expiry = retention_expiry(
                policy, _RETENTION_CATEGORIES, start=record.retrieved_at
            )
            if record.retention_expires_at:
                record_expiry = min(record_expiry, record.retention_expires_at)
            expiry_by_url[record.url] = min(
                expiry_by_url.get(record.url, source_expiry), record_expiry
            )
    expired = {url for url, value in expiry_by_url.items() if value <= now}
    retained = deepcopy(group)
    for diagnostic in retained:
        pages = diagnostic.get("pages", [])
        if isinstance(pages, list):
            for page in pages:
                if isinstance(page, dict) and isinstance(
                    page.get("facts_detected"), list
                ):
                    page["facts_detected"] = [
                        item
                        for item in page["facts_detected"]
                        if not isinstance(item, dict)
                        or str(item.get("source_url", "")) not in expired
                    ]
        if isinstance(diagnostic.get("opportunity_signals"), list):
            diagnostic["opportunity_signals"] = [
                item
                for item in diagnostic["opportunity_signals"]
                if not isinstance(item, dict)
                or str(item.get("source_url", "")) not in expired
            ]
    return (
        retained,
        min(
            [source_expiry, *[v for u, v in expiry_by_url.items() if u not in expired]]
        ),
        bool(expired),
    )


@transaction.atomic
def reassess_s2p19(source_run, *, campaigns, apply):
    """Assess without network access; apply persists a run and eligible anchors."""
    if not isinstance(apply, bool):
        raise ValueError("apply must be a boolean.")
    selected = _selected_campaigns(campaigns)
    source = AgentRun.objects.select_for_update().get(pk=source_run.pk)
    if source.status != AgentRun.Status.COMPLETED:
        raise ValueError("A completed source run is required.")
    diagnostics = source.result_data.get("company_diagnostics")
    if not isinstance(diagnostics, list) or not diagnostics:
        raise ValueError("The source run has no company diagnostics.")
    simulation = source.input_data.get("simulation") is True
    budget_key = source.input_data.get("website_budget_key")
    now = timezone.now()
    expiry = None
    if not simulation:
        policy = get_approved_policy("website", _RETENTION_CATEGORIES)
        expiry = retention_expiry(
            policy, _RETENTION_CATEGORIES, start=source.started_at or source.created_at
        )
        if expiry <= now:
            raise ValueError("The persisted website evidence has expired.")
    budget = None
    if apply and not simulation:
        if not budget_key:
            raise ValueError("The source run has no website budget key.")
        budget = lock_website_pilot_budget(str(budget_key))
    run = None
    if apply:
        run = AgentRun.objects.create(
            workflow_type="s2p19_company_reassessment",
            status=AgentRun.Status.RUNNING,
            started_at=now,
            input_data={
                "source_run_id": str(source.pk),
                "assessment_version": ASSESSMENT_VERSION,
                "campaigns": [campaign.segment for campaign in selected],
                "simulation": simulation,
                "website_budget_key": budget_key,
                "mode": "offline_reassessment",
            },
        )
    results_by_index = {}
    created_ids = []
    analysis_candidate_ids = []
    limit = min(settings.DISCOVERY_PILOT_MAX_CANDIDATES, 15)
    for key, indexed_group in _groups(diagnostics, simulation).items():
        group = [diagnostic for _, diagnostic in indexed_group]
        company = _company(key, simulation)
        candidate_expiry = expiry
        expired_evidence = False
        if not simulation:
            group, candidate_expiry, expired_evidence = _retained_group(
                group, company, policy, expiry, now
            )
        website_facts = _filtered_website_facts(group, company)
        result, facts, opportunities, ambiguous = _evaluate(
            group, company, selected, website_facts
        )
        if expired_evidence:
            result["reasons"].append("Expired source evidence was excluded.")
        if company and not ambiguous and not expired_evidence:
            try:
                prepared = prepare_candidate(
                    SimpleNamespace(matched_company=company, agent_run=source),
                    evidence_run=source,
                    include_nace_codes=False,
                    include_full_excerpts=True,
                )
                result["has_exploitable_website_fact"] = any(
                    item.get("kind") == "website_fact"
                    and item.get("category") != "company_name"
                    for item in prepared.sources.values()
                )
            except AnalysisInputError:
                pass
        if company and not ambiguous and (facts or opportunities):
            fingerprint = hashlib.sha256(
                f"{ASSESSMENT_VERSION}|{source.pk}|{company.pk}".encode()
            ).hexdigest()
            existing = DiscoveryCandidate.objects.filter(
                fingerprint=fingerprint
            ).first()
            if existing and (
                (simulation and existing.retention_expires_at is None)
                or (
                    existing.retention_expires_at is not None
                    and existing.retention_expires_at > now
                    and (
                        simulation or existing.retention_expires_at <= candidate_expiry
                    )
                )
            ):
                result["candidate_id"] = str(existing.pk)
            elif apply and existing:
                result["reasons"].append(
                    "The existing anchor has expired or exceeds source retention; "
                    "it was not changed."
                )
            elif apply and len(created_ids) >= limit:
                result["reasons"].append(
                    "The reassessment candidate limit was reached."
                )
            elif (
                apply
                and budget is not None
                and budget.candidates_retained
                >= website_pilot_global_limits(str(budget_key))[2]
            ):
                result["reasons"].append(
                    "The source pilot candidate limit was reached."
                )
            elif apply:
                supporting = facts or opportunities
                first = supporting[0]
                metadata = {
                    "campaign_assessments": result["campaign_assessments"],
                    "evidence_quality": result["evidence_quality"],
                    "intent_status": result["intent_status"],
                    "intent_evidence": result["intent_evidence"],
                    "opportunity_evidence": opportunities,
                    "source_run_id": str(source.pk),
                    "assessment_version": ASSESSMENT_VERSION,
                    "has_exploitable_website_fact": result[
                        "has_exploitable_website_fact"
                    ],
                }
                candidate = DiscoveryCandidate(
                    agent_run=run,
                    campaign=None,
                    source_key="simulated-s2p19-company"
                    if simulation
                    else "s2p19-company",
                    source_external_id=f"{source.pk}:{company.pk}",
                    source_url=first["source_url"],
                    source_domain=urlsplit(first["source_url"]).hostname or "",
                    title=company.name,
                    opportunity_type="s2p19_evidence",
                    observed_fact="\n".join(
                        f"{item['excerpt']} [source: {item['source_url']}]"
                        for item in supporting
                    )[:4000],
                    proposed_name=company.name,
                    proposed_enterprise_number=company.enterprise_number or "",
                    proposed_location=company.region,
                    proposed_company_domain=company.domain,
                    region=company.region,
                    discovered_at=source.started_at or source.created_at,
                    retention_expires_at=candidate_expiry,
                    matched_company=company,
                    match_reason="Exact persisted company identity.",
                    provenance_metadata={"simulation": simulation, "s2p19": metadata},
                    fingerprint=fingerprint,
                )
                candidate.full_clean()
                candidate.save()
                result["candidate_id"] = str(candidate.pk)
                created_ids.append(str(candidate.pk))
                if result["has_exploitable_website_fact"]:
                    analysis_candidate_ids.append(str(candidate.pk))
                if budget is not None:
                    budget.candidates_retained += 1
                    budget.save(update_fields=["candidates_retained", "updated_at"])
        result["analysis_eligible"] = bool(
            result["candidate_id"] and result["has_exploitable_website_fact"]
        )
        for index, _ in indexed_group:
            individual = deepcopy(result)
            individual["diagnostic_index"] = index
            results_by_index[index] = individual
    results = [results_by_index[index] for index in range(len(diagnostics))]
    report = {
        "source_run_id": str(source.pk),
        "reassessment_run_id": str(run.pk) if run else None,
        "assessment_version": ASSESSMENT_VERSION,
        "mode": "simulation" if simulation else "real",
        "candidates_created": created_ids,
        "analysis_candidate_ids": analysis_candidate_ids,
        "results": results,
    }
    if run:
        if created_ids:
            DiscoveryPilotUsage.objects.create(
                agent_run=run, candidates_retained=len(created_ids)
            )
        # Evidence lives in expiring anchors, not indefinitely in a new run log.
        run.result_data = {
            "source_run_id": str(source.pk),
            "assessment_version": ASSESSMENT_VERSION,
            "candidates_created": created_ids,
            "analysis_candidate_ids": analysis_candidate_ids,
            "results": [
                {
                    "diagnostic_index": item["diagnostic_index"],
                    "enterprise_number": item["enterprise_number"],
                    "candidate_id": item["candidate_id"],
                    "evidence_quality": item["evidence_quality"],
                    "intent_status": item["intent_status"],
                    "has_exploitable_website_fact": item[
                        "has_exploitable_website_fact"
                    ],
                    "analysis_eligible": item["analysis_eligible"],
                    "campaign_assessments": [
                        {
                            "campaign_id": a["campaign_id"],
                            "segment": a["segment"],
                            "potential": a["potential"],
                        }
                        for a in item["campaign_assessments"]
                    ],
                    "reasons": item["reasons"],
                }
                for item in results
            ],
        }
        run.status = AgentRun.Status.COMPLETED
        run.finished_at = timezone.now()
        run.save(update_fields=["result_data", "status", "finished_at"])
    return report
