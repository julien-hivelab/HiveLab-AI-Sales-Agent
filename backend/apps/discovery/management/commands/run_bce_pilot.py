import json
from contextlib import nullcontext
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import IntegrityError, OperationalError, transaction
from django.test.utils import override_settings
from django.utils import timezone

from apps.audit.models import AgentRun
from apps.discovery.bce_csv import (
    BCE_OPEN_DATA_FORMAT,
    BceCsvError,
    BceOpenDataCompanySource,
)
from apps.discovery.bce_csv_import import BceCsvImportService
from apps.discovery.bce_pilot import (
    BCE_PILOT_POSTAL_CODE_REGIONS,
    BcePilotDryRunWebsiteClient,
    bce_pilot_query_plan,
)
from apps.discovery.discovery_pipeline import (
    DiscoveryPipelineReport,
    DiscoveryPipelineService,
)
from apps.discovery.models import DiscoveryCandidate, WebsitePilotBudget
from apps.discovery.opportunities import is_logistics_nace_code
from apps.discovery.pilot_limits import PilotLimitReached
from apps.discovery.pilot_preflight import s2p06_website_pilot_preflight
from apps.discovery.providers import BceWebsiteProvider
from apps.discovery.retention import SourceRetentionError
from apps.discovery.safe_http import WebsiteFetchError
from apps.discovery.schemas import CandidateCompany, DiscoveryRegion
from apps.discovery.web_search import WebSearchError


class _PilotPreflightBlocked(Exception):
    def __init__(self, report: dict[str, object]) -> None:
        super().__init__("BCE website pilot preflight is blocked.")
        self.report = report


class Command(BaseCommand):
    help = "Run a bounded website pilot from selected official BCE WEB contacts."

    def add_arguments(self, parser) -> None:
        parser.add_argument("--archive", required=True)
        parser.add_argument(
            "--enterprise-number",
            action="append",
            required=True,
            help="Official BCE enterprise number; repeat for up to 10 companies.",
        )
        parser.add_argument(
            "--region-map",
            help="JSON file mapping four-digit postal codes to official region values.",
        )
        actions = parser.add_mutually_exclusive_group(required=True)
        actions.add_argument(
            "--dry-run",
            action="store_true",
            help=(
                "Run the full pipeline against simulated pages and roll back "
                "all writes."
            ),
        )
        actions.add_argument(
            "--execute",
            action="store_true",
            help="Run the pipeline against original websites after preflight.",
        )
        parser.add_argument(
            "--authorize-http",
            action="store_true",
            help="Required in addition to --execute before any website request.",
        )
        parser.add_argument(
            "--local-prototype",
            action="store_true",
            help=(
                "Use the explicit local prototype path: skips external approval "
                "references without recording them as approved."
            ),
        )
        parser.add_argument(
            "--pilot-s2-p09",
            action="store_true",
            help=(
                "Use the isolated S2-P09 budget: up to 10 companies, 3 pages each, "
                "and 60 HTTP requests."
            ),
        )
        parser.add_argument(
            "--pilot-s2-p12",
            action="store_true",
            help="Use the isolated five-company, 15-page, 30-request S2-P12 budget.",
        )
        parser.add_argument(
            "--pilot-s2-p13",
            choices=("retail", "wholesale", "industry"),
            help="Use one of three isolated 10-company, 60-request S2-P13 budgets.",
        )

    def handle(self, *args, **options) -> None:
        if options["execute"] and not options["authorize_http"]:
            raise CommandError(
                "--execute requires the explicit --authorize-http option."
            )
        if options["dry_run"] and options["authorize_http"]:
            raise CommandError("--authorize-http is valid only with --execute.")
        local_prototype = options["local_prototype"]
        pilot_s2_p09 = options["pilot_s2_p09"]
        pilot_s2_p12 = options["pilot_s2_p12"]
        pilot_s2_p13 = options["pilot_s2_p13"]
        if local_prototype and not settings.DEBUG:
            raise CommandError("--local-prototype is allowed only in DEBUG mode.")
        if pilot_s2_p09 and not local_prototype:
            raise CommandError("--pilot-s2-p09 requires --local-prototype.")
        if pilot_s2_p12 and not local_prototype:
            raise CommandError("--pilot-s2-p12 requires --local-prototype.")
        if pilot_s2_p13 and not local_prototype:
            raise CommandError("--pilot-s2-p13 requires --local-prototype.")
        if sum(bool(value) for value in (pilot_s2_p09, pilot_s2_p12, pilot_s2_p13)) > 1:
            raise CommandError("Select only one pilot profile.")
        if pilot_s2_p13 and len(options["enterprise_number"]) != 10:
            raise CommandError("--pilot-s2-p13 requires exactly ten BCE companies.")
        if pilot_s2_p12 and len(options["enterprise_number"]) != 5:
            raise CommandError("--pilot-s2-p12 requires exactly five BCE companies.")
        if pilot_s2_p09 and len(options["enterprise_number"]) != 10:
            raise CommandError("--pilot-s2-p09 requires exactly 10 BCE companies.")

        numbers = options["enterprise_number"]
        if len(numbers) > 10:
            raise CommandError("The BCE website pilot accepts at most 10 companies.")
        region_map = _read_region_map(options["region_map"])
        companies, source = _read_selected_companies(
            options["archive"],
            numbers,
            region_map,
        )
        if pilot_s2_p09:
            regions = {company.region for company in companies}
            counts = {
                region: sum(1 for company in companies if company.region == region)
                for region in regions
            }
            if (
                counts.get(DiscoveryRegion.WALLONIA) != 5
                or counts.get(DiscoveryRegion.BRUSSELS) != 5
            ):
                raise CommandError(
                    "--pilot-s2-p09 requires exactly five Walloon and five Brussels "
                    "companies."
                )
            out_of_scope = [
                company.enterprise_number or company.name
                for company in companies
                if not _has_target_nace_activity(company.nace_codes)
            ]
            if out_of_scope:
                raise CommandError(
                    "S2-P09 companies must have a target retail, wholesale, "
                    "manufacturing, or freight/logistics BCE activity; out of "
                    "scope: " + ", ".join(out_of_scope)
                )
            nace_prefixes = {
                code.replace(".", "")[:2]
                for company in companies
                for code in company.nace_codes
            }
            has_industry_fit = bool(
                nace_prefixes & {f"{value:02d}" for value in range(10, 34)}
                or any(
                    is_logistics_nace_code(code)
                    for company in companies
                    for code in company.nace_codes
                )
            )
            if "47" not in nace_prefixes or not (
                "46" in nace_prefixes or has_industry_fit
            ):
                raise CommandError(
                    "S2-P09 selection must include retail plus wholesale, "
                    "manufacturing, or logistics NACE activity."
                )
        if pilot_s2_p12:
            out_of_scope = [
                company.enterprise_number or company.name
                for company in companies
                if not _has_target_nace_activity(company.nace_codes)
            ]
            if out_of_scope:
                raise CommandError(
                    "S2-P12 companies must have a target BCE activity: "
                    + ", ".join(out_of_scope)
                )
        if pilot_s2_p13:
            out_of_scope = [
                company.enterprise_number or company.name
                for company in companies
                if not _matches_s2p13_segment(company.nace_codes, pilot_s2_p13)
            ]
            if out_of_scope:
                raise CommandError(
                    f"S2-P13 {pilot_s2_p13} companies need a matching BCE activity: "
                    + ", ".join(out_of_scope)
                )
        self._write_selection(source.file.source_date.isoformat(), companies)
        p13_budget_keys = {
            "retail": WebsitePilotBudget.Key.S2_P13_RETAIL,
            "wholesale": WebsitePilotBudget.Key.S2_P13_WHOLESALE,
            "industry": WebsitePilotBudget.Key.S2_P13_INDUSTRY,
        }
        website_budget_key = (
            p13_budget_keys[pilot_s2_p13]
            if pilot_s2_p13
            else WebsitePilotBudget.Key.S2_P12
            if pilot_s2_p12
            else WebsitePilotBudget.Key.S2_P09
            if pilot_s2_p09
            else WebsitePilotBudget.Key.S2_P06
        )
        profile_settings = {}
        if pilot_s2_p09 or pilot_s2_p13:
            profile_settings = {
                "DISCOVERY_PILOT_MAX_COMPANIES": 10,
                "DISCOVERY_PILOT_MAX_ENRICHMENT_PAGES": 30,
                "DISCOVERY_PILOT_MAX_PAGES_PER_COMPANY": 3,
                "DISCOVERY_PILOT_MAX_HTTP_REQUESTS": 60,
                "WEBSITE_RECURSIVE_CRAWL_ENABLED": True,
            }
        elif pilot_s2_p12:
            profile_settings = {
                "DISCOVERY_PILOT_MAX_COMPANIES": 5,
                "DISCOVERY_PILOT_MAX_ENRICHMENT_PAGES": 15,
                "DISCOVERY_PILOT_MAX_PAGES_PER_COMPANY": 3,
                "DISCOVERY_PILOT_MAX_HTTP_REQUESTS": 30,
                "WEBSITE_RECURSIVE_CRAWL_ENABLED": True,
            }
        if local_prototype:
            profile_settings.update(
                {
                    "DISCOVERY_ORIGINAL_PAGE_FETCH_ENABLED": True,
                    "WEBSITE_ENRICHMENT_ENABLED": True,
                    "WEBSITE_ENRICHMENT_ALLOWED_DOMAINS": tuple(
                        company.domain for company in companies
                    ),
                    "WEBSITE_RECURSIVE_CRAWL_ENABLED": bool(
                        pilot_s2_p09 or pilot_s2_p12 or pilot_s2_p13
                    ),
                }
            )

        prototype_settings = (
            override_settings(**profile_settings) if profile_settings else nullcontext()
        )
        with prototype_settings:
            if options["dry_run"]:
                with transaction.atomic():
                    self._import_selected(
                        options["archive"],
                        numbers,
                        region_map,
                        local_prototype=local_prototype,
                    )
                    preflight = s2p06_website_pilot_preflight(
                        enterprise_numbers=numbers,
                        local_prototype=local_prototype,
                        website_budget_key=website_budget_key,
                        allow_recursive_crawl=bool(
                            pilot_s2_p09 or pilot_s2_p12 or pilot_s2_p13
                        ),
                        required_http_requests=(
                            60 if pilot_s2_p09 or pilot_s2_p13 else None
                        ),
                    )
                    run, report = self._run_pipeline(
                        companies,
                        simulation=True,
                        local_prototype=local_prototype,
                        website_budget_key=website_budget_key,
                    )
                    candidate_rows = _candidate_rows(run)
                    transaction.set_rollback(True)
                self._write_preflight(preflight)
                self._write_results(report, candidate_rows, simulated=True)
                self.stdout.write(
                    self.style.SUCCESS(
                        "Dry-run complete: website responses were simulated; "
                        "database writes were rolled back and no external HTTP "
                        "was made."
                    )
                )
                return

            try:
                with transaction.atomic():
                    self._import_selected(
                        options["archive"],
                        numbers,
                        region_map,
                        local_prototype=local_prototype,
                    )
                    preflight = s2p06_website_pilot_preflight(
                        enterprise_numbers=numbers,
                        local_prototype=local_prototype,
                        website_budget_key=website_budget_key,
                        allow_recursive_crawl=bool(
                            pilot_s2_p09 or pilot_s2_p12 or pilot_s2_p13
                        ),
                        required_http_requests=(
                            60 if pilot_s2_p09 or pilot_s2_p13 else None
                        ),
                    )
                    if not preflight["ready"]:
                        raise _PilotPreflightBlocked(preflight)
            except _PilotPreflightBlocked as exc:
                self._write_preflight(exc.report)
                raise CommandError(
                    "Website pilot preflight is blocked; no website was contacted "
                    "and the selected BCE import was rolled back."
                ) from exc

            run, report = self._run_pipeline(
                companies,
                simulation=False,
                local_prototype=local_prototype,
                website_budget_key=website_budget_key,
            )
            candidate_rows = _candidate_rows(run)
            self._write_preflight(preflight)
            self._write_results(
                report,
                candidate_rows,
                simulated=False,
                local_prototype=local_prototype,
            )

    def _import_selected(
        self,
        archive: str,
        numbers: list[str],
        region_map: dict[str, DiscoveryRegion],
        *,
        local_prototype: bool = False,
    ) -> None:
        BceCsvImportService().run(
            archive,
            source_format=BCE_OPEN_DATA_FORMAT,
            enterprise_numbers=numbers,
            postal_code_regions=region_map,
            batch_size=len(numbers),
            limit=len(numbers),
            dry_run=False,
            local_prototype=local_prototype,
        )

    def _run_pipeline(
        self,
        companies: list[CandidateCompany],
        *,
        simulation: bool,
        local_prototype: bool = False,
        website_budget_key: str = WebsitePilotBudget.Key.S2_P06,
        campaigns: list[str] | None = None,
    ) -> tuple[AgentRun, DiscoveryPipelineReport]:
        campaigns = campaigns or ["odoo", "retail", "industry"]
        regions = sorted(
            {company.region for company in companies},
            key=lambda region: region.value,
        )
        run = AgentRun.objects.create(
            workflow_type="bce_website_pilot",
            status=AgentRun.Status.RUNNING,
            started_at=timezone.now(),
            input_data={
                "provider": "bce-open-data",
                "selected_company_count": len(companies),
                "regions": [region.value for region in regions],
                "campaigns": campaigns,
                "simulation": simulation,
                "local_prototype": local_prototype,
                "bce_license_approved": settings.BCE_OPEN_DATA_REUSE_APPROVED,
                "website_budget_key": website_budget_key,
                "pilot_profile": (
                    "s2-p18"
                    if website_budget_key == WebsitePilotBudget.Key.S2_P18
                    else "s2-p13"
                    if website_budget_key
                    in {
                        WebsitePilotBudget.Key.S2_P13_RETAIL,
                        WebsitePilotBudget.Key.S2_P13_WHOLESALE,
                        WebsitePilotBudget.Key.S2_P13_INDUSTRY,
                    }
                    else "s2-p12"
                    if website_budget_key == WebsitePilotBudget.Key.S2_P12
                    else "s2-p09"
                    if website_budget_key == WebsitePilotBudget.Key.S2_P09
                    else "s2-p06"
                ),
                "outreach": False,
                "llm": False,
            },
        )
        provider = BceWebsiteProvider(companies)
        website_client = BcePilotDryRunWebsiteClient(companies) if simulation else None
        try:
            report = DiscoveryPipelineService().run(
                agent_run=run,
                campaigns=campaigns,
                regions=regions,
                provider=provider,
                website_client=website_client,
                simulation=simulation,
                local_prototype=local_prototype,
                query_plan=[
                    query
                    for query in bce_pilot_query_plan(companies)
                    if query.campaign in campaigns
                ],
                selected_companies=companies,
                website_budget_key=website_budget_key,
            )
        except (
            BceCsvError,
            IntegrityError,
            OperationalError,
            PilotLimitReached,
            SourceRetentionError,
            ValueError,
            WebsiteFetchError,
            WebSearchError,
        ) as exc:
            run.status = AgentRun.Status.FAILED
            run.finished_at = timezone.now()
            run.error_message = f"Pilot failed: {type(exc).__name__}."
            run.save(update_fields=["status", "finished_at", "error_message"])
            raise CommandError(
                f"BCE website pilot failed: {type(exc).__name__}."
            ) from exc

        run.status = AgentRun.Status.COMPLETED
        run.finished_at = timezone.now()
        run.result_data = {
            "provider": "bce-open-data",
            "stats": report.stats,
            "company_diagnostics": report.company_diagnostics,
        }
        run.save(update_fields=["status", "finished_at", "result_data"])
        return run, report

    def _write_selection(self, snapshot_date: str, companies: list[CandidateCompany]):
        self.stdout.write(f"BCE snapshot: {snapshot_date}; selected: {len(companies)}")
        for company in companies:
            self.stdout.write(
                f"- {company.name} | {company.enterprise_number} | "
                f"{company.region.value} | {company.website} "
                f"| NACE={','.join(company.nace_codes) or 'unknown'} "
                "| employee count=unknown "
                "(BCE-declared website; not site-verified)"
            )

    def _write_preflight(self, report: dict[str, object]) -> None:
        self.stdout.write(
            "Real website preflight: " + ("READY" if report["ready"] else "BLOCKED")
        )
        for check in report["checks"]:
            marker = (
                "SKIP" if check.get("skipped") else "PASS" if check["ok"] else "BLOCK"
            )
            self.stdout.write(f"{marker}: {check['name']}: {check['detail']}")

    def _write_results(
        self,
        report: DiscoveryPipelineReport,
        candidate_rows: list[dict[str, object]],
        *,
        simulated: bool,
        local_prototype: bool = False,
    ) -> None:
        label = (
            "SIMULATED"
            if simulated
            else "LOCAL PROTOTYPE - ORIGINAL PAGES"
            if local_prototype
            else "ORIGINAL PAGES"
        )
        self.stdout.write(
            f"{label} pipeline results: {report.stats}; "
            f"retryable_errors_reported={len(report.errors)}"
        )
        for company in report.company_diagnostics:
            potential = company["commercial_potential"]
            self.stdout.write(
                f"- {company['name']} | BCE={company['enterprise_number']} | "
                f"{company['region']} | {', '.join(company['sector'])} | "
                f"potential={potential['score']}/100 ({potential['band']}) | "
                f"pages={company['pages_consulted']}/{company['pages_attempted']} | "
                f"HTTP={company['requests_consumed']}"
            )
            for page in company["pages"]:
                self.stdout.write(
                    f"  Page: HTTP {page['http_status']} | "
                    f"requests={page['requests_consumed']} | {page['url']}"
                )
                for response in page["related_http_responses"]:
                    self.stdout.write(
                        f"    Related HTTP: {response['http_status']} | "
                        f"{response['url']} | redirects={response['redirects']}"
                    )
                for fact in page["facts_detected"]:
                    self.stdout.write(
                        f"    Fact [{fact['category']}] {fact['excerpt']} | "
                        f"{fact['source_url']} | {fact['verification_status']}"
                    )
                for evaluation in page["rules_evaluated"]:
                    rejected = [
                        rule["reason"]
                        for rule in evaluation["rules"]
                        if not rule["matched"]
                    ]
                    matched = any(rule["matched"] for rule in evaluation["rules"])
                    self.stdout.write(
                        f"    Rules {evaluation['campaign']}: "
                        f"{'matched' if matched else 'no match'}"
                        + (f" | {'; '.join(rejected)}" if rejected else "")
                    )
                for reason in page["rejection_reasons"]:
                    self.stdout.write(f"    Rejected: {reason}")
                for opportunity in page["opportunity_decisions"]:
                    self.stdout.write(
                        f"    Opportunity {opportunity['opportunity_type']}: "
                        f"{opportunity['status']} | {opportunity['source_url']} | "
                        f"explicit need={opportunity['expressed_need']}"
                    )
            for reason in company["rejection_reasons"]:
                self.stdout.write(f"  Rejected: {reason}")
            self.stdout.write(
                f"  Site identity: {company['website_identity_status']}; "
                f"size={company['size_status']}"
            )
            for reason in potential["reasons"]:
                self.stdout.write(f"  Potential rationale: {reason}")
            self.stdout.write(f"  Next step: {company['next_action']}")
        for candidate in candidate_rows:
            enterprise_number = (
                candidate["proposed_enterprise_number"]
                or candidate["matched_company__enterprise_number"]
                or "not matched"
            )
            self.stdout.write(
                f"- {candidate['proposed_name']} | BCE={enterprise_number} | "
                f"{candidate['proposed_location']} | {candidate['opportunity_type']}"
            )
            self.stdout.write(
                f"  Observed: {candidate['observed_fact']}\n"
                f"  Explicit need: {candidate['expressed_need'] or 'not explicit'}\n"
                f"  Commercial hypothesis: "
                f"{candidate['commercial_hypothesis'] or 'none'}\n"
                f"  Original source: {candidate['source_url']}\n"
                f"  Review: {candidate['review_status']}; "
                f"{candidate['match_reason']}"
            )
            qualification = candidate["provenance_metadata"].get("qualification_score")
            if qualification is not None:
                self.stdout.write(
                    f"  Prototype qualification score: {qualification}/100 "
                    f"({candidate['provenance_metadata'].get('qualification_score_reason')})"
                )
        if local_prototype:
            self.stdout.write(
                "Local prototype only: no BCE licence acceptance or external "
                "terms approval was recorded."
            )


def _read_selected_companies(
    archive: str,
    numbers: list[str],
    region_map: dict[str, DiscoveryRegion],
) -> tuple[list[CandidateCompany], BceOpenDataCompanySource]:
    try:
        source = BceOpenDataCompanySource(
            archive,
            enterprise_numbers=numbers,
            postal_code_regions=region_map,
        )
        entries = list(source.iter_entries())
    except (BceCsvError, OSError) as exc:
        raise CommandError(f"Unable to read selected BCE records: {exc}") from exc

    companies = [
        entry.candidate
        for entry in entries
        if entry.candidate is not None
        and entry.candidate.active is True
        and entry.candidate.region
        in {DiscoveryRegion.WALLONIA, DiscoveryRegion.BRUSSELS}
        and entry.candidate.website is not None
        and entry.candidate.domain
    ]
    if len(companies) != len(numbers):
        found = {company.enterprise_number for company in companies}
        missing = sorted(set(numbers) - found)
        raise CommandError(
            "Every selected BCE number must identify one active legal entity "
            "with an unambiguous WEB URL in Wallonia or Brussels; not eligible: "
            + ", ".join(missing)
        )
    domains = [company.domain for company in companies]
    if len(set(domains)) != len(domains):
        raise CommandError(
            "Selected BCE companies share a WEB domain; resolve the ambiguity "
            "before the pilot."
        )
    return companies, source


def _read_region_map(path: str | None) -> dict[str, DiscoveryRegion]:
    result = dict(BCE_PILOT_POSTAL_CODE_REGIONS)
    if path is None:
        return result
    try:
        mapping = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise CommandError(f"Could not read region map: {exc}") from exc
    if not isinstance(mapping, dict):
        raise CommandError("Region map must be a JSON object.")
    for postal_code, region in mapping.items():
        if (
            not isinstance(postal_code, str)
            or not postal_code.isdigit()
            or len(postal_code) != 4
            or not isinstance(region, str)
        ):
            raise CommandError(
                "Region map keys must be four-digit postal codes and values "
                "must be region names."
            )
        try:
            result[postal_code] = DiscoveryRegion(region)
        except ValueError as exc:
            raise CommandError(
                f"Unknown region in map for postal code {postal_code!r}."
            ) from exc
    return result


def _has_target_nace_activity(nace_codes: list[str]) -> bool:
    prefixes = {
        code.replace(".", "")[:2] for code in nace_codes if code.replace(".", "")
    }
    return bool(
        prefixes & {"46", "47"}
        or prefixes & {f"{value:02d}" for value in range(10, 34)}
        or any(is_logistics_nace_code(code) for code in nace_codes)
    )


def _matches_s2p13_segment(nace_codes: list[str], segment: str) -> bool:
    prefixes = {
        code.replace(".", "")[:2] for code in nace_codes if code.replace(".", "")
    }
    if segment == "retail":
        return "47" in prefixes
    if segment == "wholesale":
        return "46" in prefixes
    if segment == "industry":
        return bool(
            prefixes & {f"{value:02d}" for value in range(10, 34)}
            or any(is_logistics_nace_code(code) for code in nace_codes)
        )
    raise ValueError(f"Unknown S2-P13 segment: {segment!r}.")


def _candidate_rows(run: AgentRun) -> list[dict[str, object]]:
    return list(
        DiscoveryCandidate.objects.filter(agent_run=run)
        .order_by("created_at")
        .values(
            "proposed_name",
            "proposed_enterprise_number",
            "matched_company__enterprise_number",
            "proposed_location",
            "opportunity_type",
            "source_url",
            "observed_fact",
            "expressed_need",
            "commercial_hypothesis",
            "review_status",
            "match_reason",
            "provenance_metadata",
        )
    )
