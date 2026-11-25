import json
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import IntegrityError, OperationalError, transaction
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
from apps.discovery.models import DiscoveryCandidate
from apps.discovery.pilot_limits import PilotLimitReached
from apps.discovery.pilot_preflight import s2p06_website_pilot_preflight
from apps.discovery.providers import BceWebsiteProvider
from apps.discovery.retention import SourceRetentionError
from apps.discovery.safe_http import WebsiteFetchError
from apps.discovery.schemas import CandidateCompany, DiscoveryRegion
from apps.discovery.web_search import WebSearchError


class _PilotPreflightBlocked(Exception):
    def __init__(self, report: dict[str, object]) -> None:
        super().__init__("S2-P06 website pilot preflight is blocked.")
        self.report = report


class Command(BaseCommand):
    help = "Run the S2-P06 website pipeline from selected official BCE WEB contacts."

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

    def handle(self, *args, **options) -> None:
        if options["execute"] and not options["authorize_http"]:
            raise CommandError(
                "--execute requires the explicit --authorize-http option."
            )
        if options["dry_run"] and options["authorize_http"]:
            raise CommandError("--authorize-http is valid only with --execute.")

        numbers = options["enterprise_number"]
        if len(numbers) > 10:
            raise CommandError("The BCE website pilot accepts at most 10 companies.")
        region_map = _read_region_map(options["region_map"])
        companies, source = _read_selected_companies(
            options["archive"],
            numbers,
            region_map,
        )
        self._write_selection(source.file.source_date.isoformat(), companies)

        if options["dry_run"]:
            with transaction.atomic():
                self._import_selected(
                    options["archive"],
                    numbers,
                    region_map,
                )
                preflight = s2p06_website_pilot_preflight(
                    enterprise_numbers=numbers,
                )
                run, report = self._run_pipeline(
                    companies,
                    simulation=True,
                )
                candidate_rows = _candidate_rows(run)
                transaction.set_rollback(True)
            self._write_preflight(preflight)
            self._write_results(report, candidate_rows, simulated=True)
            self.stdout.write(
                self.style.SUCCESS(
                    "Dry-run complete: website responses were simulated; "
                    "database writes were rolled back and no external HTTP was made."
                )
            )
            return

        try:
            with transaction.atomic():
                self._import_selected(
                    options["archive"],
                    numbers,
                    region_map,
                )
                preflight = s2p06_website_pilot_preflight(
                    enterprise_numbers=numbers,
                )
                if not preflight["ready"]:
                    raise _PilotPreflightBlocked(preflight)
        except _PilotPreflightBlocked as exc:
            self._write_preflight(exc.report)
            raise CommandError(
                "S2-P06 preflight is blocked; no website was contacted and "
                "the selected BCE import was rolled back."
            ) from exc

        run, report = self._run_pipeline(companies, simulation=False)
        candidate_rows = _candidate_rows(run)
        self._write_results(report, candidate_rows, simulated=False)

    def _import_selected(
        self,
        archive: str,
        numbers: list[str],
        region_map: dict[str, DiscoveryRegion],
    ) -> None:
        BceCsvImportService().run(
            archive,
            source_format=BCE_OPEN_DATA_FORMAT,
            enterprise_numbers=numbers,
            postal_code_regions=region_map,
            batch_size=len(numbers),
            limit=len(numbers),
            dry_run=False,
        )

    def _run_pipeline(
        self,
        companies: list[CandidateCompany],
        *,
        simulation: bool,
    ) -> tuple[AgentRun, DiscoveryPipelineReport]:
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
                "campaigns": ["odoo", "retail", "industry"],
                "simulation": simulation,
                "outreach": False,
                "llm": False,
            },
        )
        provider = BceWebsiteProvider(companies)
        website_client = BcePilotDryRunWebsiteClient(companies) if simulation else None
        try:
            report = DiscoveryPipelineService().run(
                agent_run=run,
                campaigns=["odoo", "retail", "industry"],
                regions=regions,
                provider=provider,
                website_client=website_client,
                simulation=simulation,
                query_plan=bce_pilot_query_plan(companies),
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
        run.result_data = {"provider": "bce-open-data", "stats": report.stats}
        run.save(update_fields=["status", "finished_at", "result_data"])
        return run, report

    def _write_selection(self, snapshot_date: str, companies: list[CandidateCompany]):
        self.stdout.write(f"BCE snapshot: {snapshot_date}; selected: {len(companies)}")
        for company in companies:
            self.stdout.write(
                f"- {company.name} | {company.enterprise_number} | "
                f"{company.region.value} | {company.website} "
                "(BCE-declared; not site-verified)"
            )

    def _write_preflight(self, report: dict[str, object]) -> None:
        self.stdout.write(
            "Real website preflight: " + ("READY" if report["ready"] else "BLOCKED")
        )
        for check in report["checks"]:
            marker = "PASS" if check["ok"] else "BLOCK"
            self.stdout.write(f"{marker}: {check['name']}: {check['detail']}")

    def _write_results(
        self,
        report: DiscoveryPipelineReport,
        candidate_rows: list[dict[str, object]],
        *,
        simulated: bool,
    ) -> None:
        label = "SIMULATED" if simulated else "ORIGINAL PAGES"
        self.stdout.write(
            f"{label} pipeline results: {report.stats}; "
            f"retryable_errors_reported={len(report.errors)}"
        )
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
        )
    )
