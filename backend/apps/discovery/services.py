import re
import unicodedata
from dataclasses import dataclass
from urllib.parse import urlsplit

from django.conf import settings
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from pydantic import ValidationError as PydanticValidationError

from apps.audit.models import AgentRun
from apps.campaigns.models import Campaign
from apps.companies.models import Company
from apps.companies.services import CompanyService
from apps.discovery.models import EstablishmentUnit
from apps.discovery.providers import CompanySource, SimulatedCompanySource
from apps.discovery.schemas import (
    CampaignDiscoveryConfig,
    CandidateCompany,
    CandidateEstablishmentUnit,
    CandidateQuery,
    DiscoveryRegion,
    ProviderPage,
    SearchQuery,
)


class DiscoveryError(ValueError):
    pass


@dataclass(frozen=True)
class DeduplicationDecision:
    action: str
    company: Company | None = None
    domain_collision: bool = False


class DeduplicationService:
    CREATE = "create"
    UPDATE = "update"
    AMBIGUOUS = "ambiguous"

    @classmethod
    def identify(
        cls,
        candidate: CandidateCompany,
        seen_domains: set[str] | None = None,
    ) -> DeduplicationDecision:
        existing = CompanyService.find_existing_company(candidate.enterprise_number)
        if existing is not None:
            return DeduplicationDecision(action=cls.UPDATE, company=existing)

        domain = normalize_domain(candidate.domain) or normalize_domain(
            str(candidate.website or "")
        )
        if not domain:
            if candidate.enterprise_number is None:
                return DeduplicationDecision(action=cls.AMBIGUOUS)
            return DeduplicationDecision(action=cls.CREATE)

        collision = Company.objects.filter(
            Q(domain__iexact=domain) | Q(domain__iexact=f"www.{domain}")
        ).exists()
        collision = collision or domain in (seen_domains or set())
        if not collision:
            return DeduplicationDecision(action=cls.CREATE)
        if candidate.enterprise_number is None:
            return DeduplicationDecision(
                action=cls.AMBIGUOUS,
                domain_collision=True,
            )
        return DeduplicationDecision(
            action=cls.CREATE,
            domain_collision=True,
        )


class DiscoveryService:
    WORKFLOW_TYPE = "prospect_discovery"

    def run(
        self,
        *,
        regions: list[DiscoveryRegion],
        campaign_segments: list[str],
        limit: int,
        dry_run: bool,
        company_source: CompanySource | None = None,
    ) -> tuple[AgentRun, dict[str, object]]:
        source = (
            company_source if company_source is not None else SimulatedCompanySource()
        )
        run = AgentRun.objects.create(
            workflow_type=self.WORKFLOW_TYPE,
            status=AgentRun.Status.RUNNING,
            started_at=timezone.now(),
            input_data={
                "regions": [region.value for region in regions],
                "campaigns": campaign_segments,
                "limit": limit,
                "dry_run": dry_run,
                "provider": getattr(source, "provider_name", type(source).__name__),
            },
        )

        try:
            report = self.discover(
                regions=regions,
                campaign_segments=campaign_segments,
                limit=limit,
                dry_run=dry_run,
                company_source=source,
            )
        except Exception as exc:
            run.status = AgentRun.Status.FAILED
            run.error_message = f"{type(exc).__name__}: {exc}"
            run.finished_at = timezone.now()
            run.save(update_fields=["status", "error_message", "finished_at"])
            raise

        run.status = AgentRun.Status.COMPLETED
        run.finished_at = timezone.now()
        run.result_data = report
        run.save(update_fields=["status", "finished_at", "result_data"])
        return run, report

    def discover(
        self,
        *,
        regions: list[DiscoveryRegion],
        campaign_segments: list[str],
        limit: int,
        dry_run: bool,
        company_source: CompanySource | None = None,
    ) -> dict[str, object]:
        source = (
            company_source if company_source is not None else SimulatedCompanySource()
        )
        return self._discover(
            regions=regions,
            campaign_segments=campaign_segments,
            limit=limit,
            dry_run=dry_run,
            company_source=source,
        )

    def _discover(
        self,
        *,
        regions: list[DiscoveryRegion],
        campaign_segments: list[str],
        limit: int,
        dry_run: bool,
        company_source: CompanySource,
    ) -> dict[str, object]:
        max_limit = settings.DISCOVERY_MAX_COMPANIES
        if max_limit < 1:
            raise DiscoveryError("DISCOVERY_MAX_COMPANIES must be positive.")
        if limit < 1 or limit > max_limit:
            raise DiscoveryError(
                f"Limit must be between 1 and DISCOVERY_MAX_COMPANIES ({max_limit})."
            )
        if not regions:
            raise DiscoveryError("At least one region is required.")
        if not campaign_segments:
            raise DiscoveryError("At least one campaign is required.")

        campaigns = {
            campaign.segment: campaign
            for campaign in Campaign.objects.filter(
                segment__in=campaign_segments,
                enabled=True,
            )
        }
        missing_campaigns = set(campaign_segments) - campaigns.keys()
        if missing_campaigns:
            raise DiscoveryError(
                "Unknown or disabled campaign(s): "
                + ", ".join(sorted(missing_campaigns))
            )
        configs = {
            segment: get_discovery_config(campaign)
            for segment, campaign in campaigns.items()
        }
        stats: dict[str, object] = {
            "dry_run": dry_run,
            "requested_limit": limit,
            "candidates_read": 0,
            "filtered_out": 0,
            "created": 0,
            "updated": 0,
            "rejected": 0,
            "duplicates": 0,
            "ambiguous": 0,
            "would_create": 0,
            "would_update": 0,
            "units_created": 0,
            "units_updated": 0,
            "campaign_matches": {segment: 0 for segment in campaign_segments},
            "company_ids": [],
            "company_campaigns": {},
            "rejection_reasons": {},
        }

        cursor = None
        visited_cursors: set[str] = set()
        seen_candidates: set[str] = set()
        seen_domains: set[str] = set()
        page_size = min(settings.DISCOVERY_BATCH_SIZE, limit)
        if page_size < 1:
            raise DiscoveryError("DISCOVERY_BATCH_SIZE must be positive.")

        while stats["candidates_read"] < limit:
            remaining = limit - int(stats["candidates_read"])
            page = company_source.discover(
                CandidateQuery(
                    regions=regions,
                    limit=min(page_size, remaining),
                    cursor=cursor,
                )
            )
            if not isinstance(page, ProviderPage):
                raise DiscoveryError("Company source returned an invalid page.")
            if not page.items:
                break

            for candidate in page.items[:remaining]:
                stats["candidates_read"] = int(stats["candidates_read"]) + 1
                matches = matching_campaigns(candidate, regions, configs)
                if not matches:
                    stats["filtered_out"] = int(stats["filtered_out"]) + 1
                    continue

                candidate_key = (
                    candidate.enterprise_number
                    or f"{candidate.provenance.source_key}:{candidate.external_id}"
                )
                if candidate_key in seen_candidates:
                    stats["duplicates"] = int(stats["duplicates"]) + 1
                    continue
                seen_candidates.add(candidate_key)

                domain = normalize_domain(candidate.domain) or normalize_domain(
                    str(candidate.website or "")
                )
                decision = DeduplicationService.identify(candidate, seen_domains)
                if domain:
                    seen_domains.add(domain)
                for segment in matches:
                    match_counts = stats["campaign_matches"]
                    if not isinstance(match_counts, dict):
                        raise RuntimeError("Invalid campaign statistics state.")
                    match_counts[segment] += 1
                if decision.domain_collision or decision.action == "ambiguous":
                    stats["ambiguous"] = int(stats["ambiguous"]) + 1
                if decision.action == DeduplicationService.AMBIGUOUS:
                    stats["rejected"] = int(stats["rejected"]) + 1
                    reason = (
                        "domain_collision_without_bce"
                        if decision.domain_collision
                        else "insufficient_identity"
                    )
                    self._count_rejection(stats, reason)
                    continue

                if dry_run:
                    key = (
                        "would_update"
                        if decision.action == "update"
                        else "would_create"
                    )
                    stats[key] = int(stats[key]) + 1
                    continue

                try:
                    with transaction.atomic():
                        company, created, unit_counts = persist_candidate(
                            candidate=candidate,
                            decision=decision,
                            requested_regions=regions,
                        )
                except DjangoValidationError:
                    stats["rejected"] = int(stats["rejected"]) + 1
                    self._count_rejection(stats, "validation_error")
                    continue

                stats["created" if created else "updated"] = (
                    int(stats["created" if created else "updated"]) + 1
                )
                stats["units_created"] = int(stats["units_created"]) + unit_counts[0]
                stats["units_updated"] = int(stats["units_updated"]) + unit_counts[1]
                company_id = str(company.pk)
                company_ids = stats["company_ids"]
                company_campaigns = stats["company_campaigns"]
                if not isinstance(company_ids, list) or not isinstance(
                    company_campaigns, dict
                ):
                    raise RuntimeError("Invalid discovery company statistics.")
                if company_id not in company_ids:
                    company_ids.append(company_id)
                matched_campaigns = company_campaigns.setdefault(company_id, [])
                for segment in matches:
                    if segment not in matched_campaigns:
                        matched_campaigns.append(segment)

            next_cursor = page.next_cursor
            if next_cursor is None:
                break
            if next_cursor == cursor or next_cursor in visited_cursors:
                raise DiscoveryError("Company source returned a repeated cursor.")
            visited_cursors.add(next_cursor)
            cursor = next_cursor

        return stats

    @staticmethod
    def _count_rejection(stats: dict[str, object], reason: str) -> None:
        reasons = stats["rejection_reasons"]
        if not isinstance(reasons, dict):
            raise RuntimeError("Invalid rejection statistics state.")
        reasons[reason] = reasons.get(reason, 0) + 1


def get_discovery_config(campaign: Campaign) -> CampaignDiscoveryConfig:
    filters = campaign.filters
    if not isinstance(filters, dict):
        raise DiscoveryError(f"Invalid filters for campaign {campaign.segment!r}.")
    try:
        return CampaignDiscoveryConfig.model_validate(filters.get("discovery", {}))
    except PydanticValidationError as exc:
        raise DiscoveryError(
            f"Invalid discovery configuration for campaign {campaign.segment!r}: {exc}"
        ) from exc


def build_search_queries(
    campaign: Campaign,
    config: CampaignDiscoveryConfig,
    regions: list[DiscoveryRegion],
) -> list[SearchQuery]:
    keywords = config.include_keywords or config.sector_categories
    queries = []
    for region in regions:
        if region not in config.regions:
            continue
        for language in config.languages:
            localized_keywords = config.include_keywords_by_language.get(language)
            localized_templates = config.query_templates_by_language.get(language)
            selected_keywords = localized_keywords or keywords
            selected_templates = localized_templates or config.query_templates
            for keyword in selected_keywords:
                for template in selected_templates:
                    queries.append(
                        SearchQuery(
                            campaign=campaign.segment,
                            region=region,
                            language=language,
                            query=template.format(
                                keyword=keyword,
                                region=region.value,
                                language=language.value,
                            ),
                        )
                    )
    unique_queries = {}
    for query in queries:
        unique_queries.setdefault(
            (query.campaign, query.region, query.language, query.query), query
        )
    return list(unique_queries.values())


def matching_campaigns(
    candidate: CandidateCompany,
    requested_regions: list[DiscoveryRegion],
    configs: dict[str, CampaignDiscoveryConfig],
) -> list[str]:
    if candidate.active is False:
        return []
    candidate_regions = {candidate.region}
    candidate_regions.update(
        unit.region
        for unit in candidate.establishment_units
        if unit.active is not False
    )
    text = normalize_text(
        " ".join(
            [
                candidate.name,
                candidate.search_text,
                *candidate.sector_categories,
                *candidate.nace_codes,
            ]
        )
    )
    matches = []
    for segment, config in configs.items():
        allowed_regions = set(config.regions).intersection(requested_regions)
        if not candidate_regions.intersection(allowed_regions):
            continue
        category_match = bool(
            set(candidate.sector_categories).intersection(config.sector_categories)
        )
        nace_match = any(
            candidate_code.startswith(configured_code)
            for candidate_code in candidate.nace_codes
            for configured_code in config.nace_codes
        )
        if config.sector_categories or config.nace_codes:
            if not (category_match or nace_match):
                continue
        if config.include_keywords and not any(
            contains_term(text, keyword) for keyword in config.include_keywords
        ):
            continue
        if any(contains_term(text, keyword) for keyword in config.exclude_keywords):
            continue
        matches.append(segment)
    return matches


def persist_candidate(
    *,
    candidate: CandidateCompany,
    decision: DeduplicationDecision,
    requested_regions: list[DiscoveryRegion],
) -> tuple[Company, bool, tuple[int, int]]:
    if decision.action == DeduplicationService.AMBIGUOUS:
        raise DiscoveryError("A domain collision requires manual review.")
    attributes: dict[str, object] = {}
    domain = normalize_domain(candidate.domain) or normalize_domain(
        str(candidate.website or "")
    )
    if domain:
        attributes["domain"] = domain
    if candidate.website:
        attributes["website"] = str(candidate.website)
    if candidate.address:
        attributes["address"] = candidate.address
    if candidate.postal_code:
        attributes["postal_code"] = candidate.postal_code
    if candidate.region != DiscoveryRegion.UNKNOWN:
        attributes["region"] = candidate.region.value
    if candidate.active is not None:
        attributes["is_active"] = candidate.active
    if candidate.nace_codes:
        attributes["nace_codes"] = candidate.nace_codes
    company, created = CompanyService.create_or_update_company_with_status(
        name=candidate.name,
        enterprise_number=candidate.enterprise_number,
        **attributes,
    )
    units_created = 0
    units_updated = 0
    for unit in candidate.establishment_units:
        if unit.region not in requested_regions:
            continue
        _, unit_created = upsert_establishment_unit(company, unit)
        if unit_created:
            units_created += 1
        else:
            units_updated += 1
    return company, created, (units_created, units_updated)


def upsert_establishment_unit(
    company: Company,
    candidate: CandidateEstablishmentUnit,
) -> tuple[EstablishmentUnit, bool]:
    defaults = {
        "company": company,
        "address": candidate.address,
        "postal_code": candidate.postal_code,
        "region": candidate.region.value,
        "is_active": candidate.active,
        "nace_codes": candidate.nace_codes,
    }
    proposed = EstablishmentUnit(
        establishment_number=candidate.establishment_number,
        **defaults,
    )
    proposed.full_clean(validate_unique=False)
    unit, created = EstablishmentUnit.objects.get_or_create(
        establishment_number=candidate.establishment_number,
        defaults=defaults,
    )
    if unit.company_id != company.pk:
        raise DjangoValidationError(
            {
                "establishment_number": (
                    "This establishment unit is already linked to another company."
                )
            }
        )
    if not created:
        changed_fields = []
        for field, value in defaults.items():
            if field != "company" and getattr(unit, field) != value:
                setattr(unit, field, value)
                changed_fields.append(field)
        if changed_fields:
            unit.full_clean()
            unit.save(update_fields=[*changed_fields, "updated_at"])
    return unit, created


def normalize_domain(value: str) -> str:
    if not value:
        return ""
    parsed = urlsplit(value if "://" in value else f"//{value}")
    host = (parsed.hostname or "").rstrip(".").casefold()
    if host.startswith("www."):
        host = host[4:]
    return host


def normalize_text(value: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def contains_term(text: str, term: str) -> bool:
    normalized_term = normalize_text(term)
    if not normalized_term:
        return False
    if " " in normalized_term:
        return normalized_term in text
    return re.search(rf"(?<!\w){re.escape(normalized_term)}(?!\w)", text) is not None
