import html
import ipaddress
from io import StringIO
from urllib.parse import urlsplit

from celery import Task
from django.conf import settings
from django.core.management import call_command
from django.db import transaction
from django.test.utils import override_settings
from django.utils import timezone

from apps.audit.models import AgentRun
from apps.audit.orchestration import safe_error
from apps.companies.models import Company
from apps.discovery.bce_csv import BCE_OPEN_DATA_FORMAT
from apps.discovery.bce_pilot import (
    BCE_PILOT_POSTAL_CODE_REGIONS,
    BcePilotDryRunWebsiteClient,
    bce_pilot_query_plan,
)
from apps.discovery.bce_selection import select_bce_numbers
from apps.discovery.discovery_pipeline import CompanyIdentity, DiscoveryPipelineService
from apps.discovery.management.commands.run_bce_pilot import (
    Command as BcePilotCommand,
)
from apps.discovery.models import (
    DiscoveryCandidate,
    ProspectLLMAnalysis,
    WebsitePilotBudget,
)
from apps.discovery.pilot_preflight import s2p06_website_pilot_preflight
from apps.discovery.providers import BceWebsiteProvider
from apps.discovery.s2p19_assessment import reassess_s2p19
from apps.discovery.schemas import CandidateCompany, DiscoveryRegion, SourceProvenance
from config.celery import app

WORKFLOW = "discovery_control"


class DiscoveryTask(Task):
    acks_late = False
    reject_on_worker_lost = False

    def on_failure(self, exc, task_id, args, kwargs, einfo):
        run_id = args[0]
        AgentRun.objects.filter(
            pk=run_id, status__in=[AgentRun.Status.PENDING, AgentRun.Status.RUNNING]
        ).update(
            status=AgentRun.Status.FAILED,
            finished_at=timezone.now(),
            error_message=safe_error(exc),
        )


def _update(run_id, **values):
    with transaction.atomic():
        run = AgentRun.objects.select_for_update().get(pk=run_id)
        if run.status in (AgentRun.Status.FAILED, AgentRun.Status.COMPLETED):
            raise ValueError("This discovery execution is already finished.")
        data = dict(run.result_data)
        data.update(values)
        run.result_data = data
        run.status = AgentRun.Status.RUNNING
        run.started_at = run.started_at or timezone.now()
        run.save(update_fields=["result_data", "status", "started_at"])
        return data


def _next(run_id, step):
    options = (
        {"soft_time_limit": 900, "time_limit": 960}
        if step in {"select", "prepare"}
        else {}
    )
    discovery_step_task.apply_async(args=[run_id, step], queue="discovery", **options)


def _selection_quotas(profile, limit):
    if profile == "all":
        return {"all": limit}
    if profile == "pilot_100" and limit == 100:
        return {"retail": 35, "wholesale": 35, "industry": 30}
    raise ValueError("The pilot selection profile requires exactly 100 companies.")


def _require_local_ollama():
    if settings.LLM_PROVIDER != "ollama":
        raise ValueError("The real pilot requires LLM_PROVIDER=ollama.")
    host = urlsplit(settings.LLM_OLLAMA_BASE_URL).hostname
    if host in {"localhost", "host.docker.internal"}:
        return
    try:
        address = ipaddress.ip_address(host or "")
    except ValueError as exc:
        raise ValueError("Ollama must use a local or private IP address.") from exc
    networks = [
        ipaddress.ip_network("127.0.0.0/8"),
        ipaddress.ip_network("10.0.0.0/8"),
        ipaddress.ip_network("172.16.0.0/12"),
        ipaddress.ip_network("192.168.0.0/16"),
        ipaddress.ip_network("::1/128"),
        ipaddress.ip_network("fc00::/7"),
    ]
    if not any(address in network for network in networks):
        raise ValueError("Ollama must use a local or private IP address.")


def _simulated_batch(root, batch):
    companies = []
    records = {}
    sector_codes = ("47110", "46340", "16230")
    for index in batch:
        region = root.input_data["regions"][index % len(root.input_data["regions"])]
        domain = f"simulation-{root.pk.hex}-{index}.example.invalid"
        name = f"Simulation entreprise {index + 1}"
        company, _ = Company.objects.get_or_create(
            domain=domain,
            is_simulated=True,
            defaults={
                "name": name,
                "website": f"https://{domain}/",
                "region": region,
                "is_active": True,
                "nace_codes": [sector_codes[index % len(sector_codes)]],
            },
        )
        records[domain] = company
        companies.append(
            CandidateCompany(
                external_id=str(company.pk),
                name=name,
                domain=domain,
                website=company.website,
                region=DiscoveryRegion(region),
                active=True,
                nace_codes=company.nace_codes,
                provenance=SourceProvenance(
                    source_key="simulation",
                    external_id=str(company.pk),
                    url=company.website,
                    retrieved_at=timezone.now(),
                ),
            )
        )
    return companies, records


class SyntheticWebsiteClient(BcePilotDryRunWebsiteClient):
    def get(self, url, *, authorize_url=None, request_budget_callback=None):
        response = super().get(
            url,
            authorize_url=authorize_url,
            request_budget_callback=request_budget_callback,
        )
        if urlsplit(url).path == "/robots.txt":
            return response
        company = self._companies[urlsplit(url).hostname]
        body = (
            f"<html><head><title>{html.escape(company.name)}</title></head>"
            f"<body><h1>{html.escape(company.name)}</h1>"
            "<p>Nous distribuons des produits aux professionnels et assurons "
            "la livraison de nos produits.</p></body></html>"
        ).encode()
        return response.__class__(
            url=response.url,
            status_code=response.status_code,
            headers=response.headers,
            body=body,
        )


class SyntheticMatching:
    def __init__(self, records):
        self.records = records

    def identify(self, page):
        domain = urlsplit(page.url).hostname
        company = self.records[domain]
        return CompanyIdentity(
            name=company.name,
            enterprise_number=None,
            region=company.region,
            domain=domain,
            matched_company=company,
            review_status=DiscoveryCandidate.ReviewStatus.PENDING,
            match_reason="Synthetic company and synthetic website.",
            bce_conflict=False,
        )


def _simulation_source(root, batch):
    companies, records = _simulated_batch(root, batch)
    run = AgentRun.objects.create(
        workflow_type="bce_website_pilot",
        status=AgentRun.Status.RUNNING,
        started_at=timezone.now(),
        input_data={
            "simulation": True,
            "website_budget_key": WebsitePilotBudget.Key.S2_P18,
            "parent_run_id": str(root.pk),
        },
    )
    provider = BceWebsiteProvider(companies)
    provider.provider_name = "simulation"
    report = DiscoveryPipelineService(company_matching=SyntheticMatching(records)).run(
        agent_run=run,
        campaigns=root.input_data["campaigns"],
        regions=[DiscoveryRegion(value) for value in root.input_data["regions"]],
        provider=provider,
        website_client=SyntheticWebsiteClient(companies),
        simulation=True,
        query_plan=[
            query
            for query in bce_pilot_query_plan(companies)
            if query.campaign in root.input_data["campaigns"]
        ],
        selected_companies=companies,
        website_budget_key=WebsitePilotBudget.Key.S2_P18,
    )
    diagnostics = list(report.company_diagnostics)
    for diagnostic in diagnostics:
        company = records[urlsplit(diagnostic["website"]).hostname]
        diagnostic["simulated_company_id"] = str(company.pk)
        diagnostic["website_identity_status"] = "Synthetic website; not BCE data."
        for page in diagnostic["pages"]:
            for fact in page["facts_detected"]:
                fact["verification_status"] = "simulated"
    run.result_data = {"stats": report.stats, "company_diagnostics": diagnostics}
    run.status = AgentRun.Status.COMPLETED
    run.finished_at = timezone.now()
    run.save(update_fields=["status", "finished_at", "result_data"])
    return run, report


def _prototype_settings(companies):
    return {
        "DISCOVERY_ORIGINAL_PAGE_FETCH_ENABLED": True,
        "WEBSITE_ENRICHMENT_ENABLED": True,
        "WEBSITE_RECURSIVE_CRAWL_ENABLED": True,
        "WEBSITE_ENRICHMENT_ALLOWED_DOMAINS": tuple(
            company.domain for company in companies
        ),
        "DISCOVERY_PILOT_MAX_HTTP_REQUESTS": 60,
    }


def _prepare_real_batch(batch):
    if not settings.DEBUG:
        raise ValueError("The local prototype is available only in DEBUG mode.")
    _require_local_ollama()
    archive = settings.DISCOVERY_BCE_ARCHIVE
    command = BcePilotCommand(stdout=StringIO())
    with transaction.atomic():
        command._import_selected(
            archive, batch, BCE_PILOT_POSTAL_CODE_REGIONS, local_prototype=True
        )
        companies = list(Company.objects.filter(enterprise_number__in=batch))
        with override_settings(**_prototype_settings(companies)):
            preflight = s2p06_website_pilot_preflight(
                enterprise_numbers=batch,
                local_prototype=True,
                website_budget_key=WebsitePilotBudget.Key.S2_P18,
                allow_recursive_crawl=True,
                required_http_requests=1,
            )
            if not preflight["ready"]:
                blocked = [
                    item["name"] + ": " + item["detail"]
                    for item in preflight["checks"]
                    if not item["ok"] and not item.get("skipped")
                ]
                raise ValueError("Preflight blocked: " + "; ".join(blocked))


def _real_source(root, number):
    _require_local_ollama()
    company = Company.objects.get(enterprise_number=number, is_simulated=False)
    record = (
        company.source_records.filter(
            source__source_type="bce_csv",
            metadata__format=BCE_OPEN_DATA_FORMAT,
            metadata__enterprise_active=True,
            metadata__enterprise_region=company.region,
            metadata__enterprise_domain=company.domain,
            retention_expires_at__gt=timezone.now(),
        )
        .order_by("-retrieved_at")
        .first()
    )
    if record is None:
        raise ValueError("A current BCE source record is required.")
    candidate = CandidateCompany(
        external_id=record.external_id or str(record.pk),
        name=company.name,
        enterprise_number=company.enterprise_number,
        address=company.address,
        postal_code=company.postal_code,
        domain=company.domain,
        website=company.website,
        region=DiscoveryRegion(company.region),
        active=company.is_active,
        nace_codes=company.nace_codes,
        provenance=SourceProvenance(
            source_key="bce_csv",
            external_id=record.external_id or str(record.pk),
            url=record.url,
            retrieved_at=record.retrieved_at,
        ),
    )
    command = BcePilotCommand(stdout=StringIO())
    with override_settings(**_prototype_settings([company])):
        preflight = s2p06_website_pilot_preflight(
            enterprise_numbers=[number],
            local_prototype=True,
            website_budget_key=WebsitePilotBudget.Key.S2_P18,
            allow_recursive_crawl=True,
            required_http_requests=1,
        )
        if not preflight["ready"]:
            blocked = [
                item["name"] + ": " + item["detail"]
                for item in preflight["checks"]
                if not item["ok"] and not item.get("skipped")
            ]
            raise ValueError("Preflight blocked: " + "; ".join(blocked))
        return command._run_pipeline(
            [candidate],
            simulation=False,
            local_prototype=True,
            website_budget_key=WebsitePilotBudget.Key.S2_P18,
            campaigns=root.input_data["campaigns"],
        )


@app.task(
    bind=True,
    base=DiscoveryTask,
    name="apps.discovery.tasks.discovery_step_task",
)
def discovery_step_task(self, run_id, step):
    root = AgentRun.objects.get(pk=run_id)
    if step == "select":
        _update(run_id, current_step="selection")
        limit = root.input_data["limit"]
        if root.input_data["mode"] == "simulated":
            selection = list(range(limit))
        else:
            _require_local_ollama()
            groups = select_bce_numbers(
                settings.DISCOVERY_BCE_ARCHIVE,
                quotas=_selection_quotas(
                    root.input_data.get("selection_profile", "all"), limit
                ),
                regions=[
                    DiscoveryRegion(value) for value in root.input_data["regions"]
                ],
            )
            selection = [number for numbers in groups.values() for number in numbers]
        _update(
            run_id, selection=selection, selected=len(selection), current_step="queued"
        )
        _next(run_id, "batch")
        return

    data = root.result_data
    if step == "prepare":
        start = data["processed"]
        batch = data["selection"][start : start + 10]
        _prepare_real_batch(batch)
        _update(run_id, prepared_until=start + len(batch))
        _next(run_id, "batch")
        return
    if step == "batch":
        start = data["processed"]
        selection = data["selection"]
        if start >= len(selection):
            with transaction.atomic():
                root = AgentRun.objects.select_for_update().get(pk=run_id)
                root.result_data["current_step"] = "completed"
                root.status = AgentRun.Status.COMPLETED
                root.finished_at = timezone.now()
                root.save(update_fields=["result_data", "status", "finished_at"])
            return
        simulated = root.input_data["mode"] == "simulated"
        if not simulated and start >= data.get("prepared_until", 0):
            _update(run_id, current_step="bce_import")
            _next(run_id, "prepare")
            return
        _update(run_id, current_step="website_enrichment")
        batch = selection[start : start + (10 if simulated else 1)]
        source, report = (
            _simulation_source(root, batch)
            if simulated
            else _real_source(root, batch[0])
        )
        _update(run_id, current_step="qualification")
        assessment = reassess_s2p19(
            source, campaigns=root.input_data["campaigns"], apply=True
        )
        candidates = assessment["candidates_created"]
        pending_analyses = assessment["analysis_candidate_ids"]
        _update(
            run_id,
            processed=start + len(batch),
            candidates=data["candidates"] + len(candidates),
            evidence_run_id=str(source.pk),
            reassessment_run_id=assessment["reassessment_run_id"],
            pending_candidates=pending_analyses,
            warnings=data["warnings"]
            + [
                f"Website: {item.get('error', item.get('status_code', 'error'))}"
                for item in report.errors
            ],
        )
        _next(run_id, "analysis" if pending_analyses else "batch")
        return
    if step == "analysis":
        pending = data["pending_candidates"]
        if not pending:
            _next(run_id, "batch")
            return
        _update(run_id, current_step="analysis")
        simulation = root.input_data["mode"] == "simulated"
        if not simulation:
            _require_local_ollama()
        call_command(
            "analyze_prospects_llm",
            source_run_id=data["reassessment_run_id"],
            evidence_run_id=data["evidence_run_id"],
            candidate_id=[pending[0]],
            schema_version="commercial_hypotheses_v3",
            campaign=root.input_data["campaigns"],
            provider="mock" if simulation else "ollama",
            model="mock-v1" if simulation else settings.LLM_MODEL,
            live=not simulation,
            apply=True,
            stdout=StringIO(),
        )
        count = ProspectLLMAnalysis.objects.filter(
            candidate_id=pending[0], status=ProspectLLMAnalysis.Status.COMPLETED
        ).count()
        if not count:
            raise ValueError("The analysis did not produce a persisted result.")
        _update(
            run_id,
            analyses=data["analyses"] + 1,
            pending_candidates=pending[1:],
        )
        _next(run_id, "analysis" if len(pending) > 1 else "batch")
        return
    raise ValueError("Unknown discovery step.")
