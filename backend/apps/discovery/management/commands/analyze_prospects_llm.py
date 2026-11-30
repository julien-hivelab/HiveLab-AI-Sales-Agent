import time
from dataclasses import dataclass
from decimal import Decimal

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from apps.audit.models import AgentRun
from apps.campaigns.models import Campaign
from apps.discovery.llm.campaign_capabilities import (
    CampaignCapabilities,
    load_campaign_capabilities,
)
from apps.discovery.llm.commercial_hypotheses import (
    SCHEMA_VERSION,
    SCHEMA_VERSION_V3,
    assemble_hypotheses,
    assemble_hypotheses_v3,
    hypotheses_json_schema,
    hypotheses_v3_json_schema,
    prepare_hypotheses_candidate,
    prepare_hypotheses_v3_candidate,
)
from apps.discovery.llm.costs import (
    estimated_call_cost,
    max_output_tokens,
    maximum_call_cost,
)
from apps.discovery.llm.factory import PROVIDER_NAMES, create_provider
from apps.discovery.llm.providers import LLMCompletion, LLMProvider, LLMProviderError
from apps.discovery.llm.service import (
    AnalysisInputError,
    AnalysisOutputError,
    PreparedCandidate,
)
from apps.discovery.models import DiscoveryCandidate, ProspectLLMAnalysis


@dataclass(frozen=True)
class ModelSelection:
    provider: str
    model: str


@dataclass(frozen=True)
class PlannedCall:
    prepared: PreparedCandidate
    selection: ModelSelection
    provider: LLMProvider
    output_token_limit: int
    reserved_cost: Decimal


class Command(BaseCommand):
    help = (
        "Analyze persisted prospect evidence with mock, local Ollama, or an "
        "OpenAI-compatible LLM; this command never fetches company websites."
    )

    def add_arguments(self, parser) -> None:
        parser.add_argument("--source-run-id", required=True)
        parser.add_argument(
            "--schema-version",
            choices=[SCHEMA_VERSION, SCHEMA_VERSION_V3],
            default=SCHEMA_VERSION,
        )
        parser.add_argument(
            "--campaign",
            action="append",
            default=[],
            help="Campaign segment for v3; repeat to select multiple segments.",
        )
        parser.add_argument(
            "--evidence-run-id",
            help="Use newer persisted diagnostics for the same matched companies.",
        )
        parser.add_argument("--candidate-id", action="append", default=[])
        parser.add_argument("--provider", choices=sorted(PROVIDER_NAMES))
        parser.add_argument("--model")
        parser.add_argument("--compare-provider", choices=sorted(PROVIDER_NAMES))
        parser.add_argument("--compare-model")
        parser.add_argument(
            "--live",
            action="store_true",
            help="Allow a non-mock provider to contact its configured endpoint.",
        )
        parser.add_argument(
            "--authorize-paid",
            action="store_true",
            help="Explicitly authorize calls to the external OpenAI-compatible API.",
        )
        parser.add_argument(
            "--apply",
            action="store_true",
            help="Persist the execution, structured fiches, token usage, and costs.",
        )

    def handle(self, *args, **options) -> None:
        selections = self._selections(options)
        schema_version = options["schema_version"]
        if schema_version == SCHEMA_VERSION_V3:
            if not options["campaign"]:
                raise CommandError(
                    "Schema v3 requires at least one --campaign segment."
                )
            if options["compare_provider"] or options["compare_model"]:
                raise CommandError(
                    "Schema v3 makes one model call per company; comparison is "
                    "not supported."
                )
        elif options["campaign"]:
            raise CommandError("--campaign is only supported with schema v3.")

        source_run = self._get_source_run(options["source_run_id"])
        evidence_run = (
            self._get_source_run(options["evidence_run_id"])
            if options["evidence_run_id"]
            else source_run
        )
        capabilities = None
        selected_campaigns = []
        if schema_version == SCHEMA_VERSION_V3:
            try:
                capabilities = load_campaign_capabilities()
                selected_campaigns = self._get_campaigns(
                    options["campaign"], capabilities
                )
            except AnalysisInputError as exc:
                raise CommandError(str(exc)) from exc
        candidates = self._get_candidates(
            source_run,
            options["candidate_id"],
            schema_version=schema_version,
        )
        try:
            if schema_version == SCHEMA_VERSION_V3:
                prepared = [
                    prepare_hypotheses_v3_candidate(
                        candidate,
                        evidence_run=evidence_run,
                        campaigns=selected_campaigns,
                        capabilities=capabilities,
                    )
                    for candidate in candidates
                ]
            else:
                prepared = [
                    prepare_hypotheses_candidate(
                        candidate,
                        evidence_run=evidence_run,
                    )
                    for candidate in candidates
                ]
        except AnalysisInputError as exc:
            raise CommandError(str(exc)) from exc
        self._validate_authorizations(selections, options)
        try:
            calls, providers, reserved_cost = self._plan_calls(prepared, selections)
        except LLMProviderError as exc:
            raise CommandError(str(exc)) from exc
        if reserved_cost > settings.LLM_MAX_BUDGET_USD_PER_RUN:
            self._close_providers(providers)
            raise CommandError(
                "Conservative maximum estimated cost exceeds "
                "LLM_MAX_BUDGET_USD_PER_RUN; no model request was sent."
            )
        if (
            any(selection.provider != "mock" for selection in selections)
            and not options["apply"]
        ):
            self._close_providers(providers)
            raise CommandError(
                "Use --apply for non-mock calls so usage and estimated costs are "
                "persisted."
            )

        run = None
        if options["apply"]:
            run = AgentRun.objects.create(
                workflow_type="prospect_llm_analysis",
                status=AgentRun.Status.RUNNING,
                started_at=timezone.now(),
                input_data={
                    "source_run_id": str(source_run.pk),
                    "evidence_run_id": str(evidence_run.pk),
                    "candidate_ids": [str(item.candidate.pk) for item in prepared],
                    "provider_models": [
                        {"provider": item.provider, "model": item.model}
                        for item in selections
                    ],
                    "comparison": len(selections) > 1,
                    "max_tokens_per_company": settings.LLM_MAX_TOKENS_PER_COMPANY,
                    "max_output_tokens": settings.LLM_MAX_OUTPUT_TOKENS,
                    "output_language": settings.LLM_OUTPUT_LANGUAGE,
                    "schema_version": schema_version,
                    **(
                        {
                            "selected_campaigns": [
                                item["segment"] for item in selected_campaigns
                            ]
                        }
                        if schema_version == SCHEMA_VERSION_V3
                        else {}
                    ),
                    "nace_codes_included": False,
                    "max_budget_usd": str(settings.LLM_MAX_BUDGET_USD_PER_RUN),
                    "input_fingerprints": {
                        str(item.candidate.pk): item.fingerprint for item in prepared
                    },
                },
            )

        analysis_source_run = (
            source_run if schema_version == SCHEMA_VERSION_V3 else evidence_run
        )
        try:
            self._check_models(selections, providers)
        except LLMProviderError as exc:
            if run is not None:
                for call in calls:
                    self._save_failed_analysis(
                        call,
                        run,
                        analysis_source_run,
                        None,
                        0,
                        str(exc),
                    )
                self._finish_run(run, AgentRun.Status.FAILED, error=str(exc))
            self._close_providers(providers)
            raise CommandError(str(exc)) from exc

        try:
            completed = self._execute_calls(
                calls,
                run,
                analysis_source_run,
                schema_version=schema_version,
                selected_campaigns=[item["segment"] for item in selected_campaigns],
                capabilities=capabilities,
            )
        except (LLMProviderError, AnalysisOutputError) as exc:
            if run is not None:
                self._finish_run(run, AgentRun.Status.FAILED, error=str(exc))
            self._close_providers(providers)
            raise CommandError(str(exc)) from exc
        self._close_providers(providers)

        if run is not None:
            self._finish_run(
                run,
                AgentRun.Status.COMPLETED,
                result={
                    "analyses_completed": len(completed),
                    "estimated_cost_usd": str(
                        sum(
                            (item["estimated_cost_usd"] for item in completed),
                            Decimal(),
                        )
                    ),
                    "provider_models": [
                        {"provider": item.provider, "model": item.model}
                        for item in selections
                    ],
                    "analysis_ids": [item["id"] for item in completed],
                },
            )
        self._print_results(completed, run)

    def _selections(self, options) -> list[ModelSelection]:
        primary = ModelSelection(
            provider=(options["provider"] or settings.LLM_PROVIDER).casefold(),
            model=(options["model"] or settings.LLM_MODEL).strip(),
        )
        selections = [primary]
        compare_provider = options["compare_provider"]
        compare_model = options["compare_model"]
        if bool(compare_provider) != bool(compare_model):
            raise CommandError(
                "Provide both --compare-provider and --compare-model to compare."
            )
        if compare_provider and compare_model:
            selections.append(
                ModelSelection(provider=compare_provider, model=compare_model.strip())
            )
        if any(not item.model or len(item.model) > 128 for item in selections):
            raise CommandError("Each selected model must contain 1 to 128 characters.")
        if len(set(selections)) != len(selections):
            raise CommandError(
                "Comparison requires two different provider/model pairs."
            )
        return selections

    def _get_source_run(self, run_id: str) -> AgentRun:
        try:
            run = AgentRun.objects.get(pk=run_id, status=AgentRun.Status.COMPLETED)
        except AgentRun.DoesNotExist as exc:
            raise CommandError(
                "A completed persisted discovery run is required."
            ) from exc
        return run

    def _get_candidates(
        self,
        source_run: AgentRun,
        candidate_ids: list[str],
        *,
        schema_version: str = SCHEMA_VERSION,
    ) -> list[DiscoveryCandidate]:
        candidates = DiscoveryCandidate.objects.filter(
            agent_run=source_run,
            matched_company__isnull=False,
        ).select_related("matched_company", "agent_run")
        if schema_version == SCHEMA_VERSION_V3:
            candidates = candidates.filter(
                source_key__in=["s2p19-company", "simulated-s2p19-company"],
                opportunity_type="s2p19_evidence",
                campaign__isnull=True,
            ).order_by("matched_company_id", "created_at", "pk")
        else:
            candidates = candidates.filter(
                opportunity_type__in=["qualified_fit", "qualified_opportunity"],
            )
        if candidate_ids:
            candidates = candidates.filter(pk__in=candidate_ids)
        result = list(candidates)
        if schema_version == SCHEMA_VERSION_V3:
            unique_by_company = {}
            for candidate in result:
                expected_key = (
                    "simulated-s2p19-company"
                    if candidate.matched_company.is_simulated
                    else "s2p19-company"
                )
                if candidate.source_key == expected_key:
                    unique_by_company.setdefault(
                        candidate.matched_company_id, candidate
                    )
            result = list(unique_by_company.values())
        if not result:
            message = (
                "No matched S2-P19 company anchors were found for the run."
                if schema_version == SCHEMA_VERSION_V3
                else "No qualified, matched candidates were found for the run."
            )
            raise CommandError(message)
        return result

    def _get_campaigns(
        self,
        campaign_segments: list[str],
        capabilities: CampaignCapabilities,
    ) -> list[dict[str, str]]:
        if len(campaign_segments) != len(set(campaign_segments)):
            raise CommandError("Each --campaign segment may be selected only once.")
        if set(campaign_segments) - capabilities.campaigns.keys():
            raise CommandError("Each --campaign must name a configured segment.")
        campaigns = {
            campaign.segment: campaign
            for campaign in Campaign.objects.filter(
                segment__in=campaign_segments,
                enabled=True,
            )
        }
        missing = set(campaign_segments) - campaigns.keys()
        if missing:
            raise CommandError(
                "Every selected campaign must exist and be enabled in the database."
            )
        return [
            {"segment": segment, "name": campaigns[segment].name}
            for segment in campaign_segments
        ]

    def _validate_authorizations(self, selections, options) -> None:
        for selection in selections:
            if selection.provider != "mock" and not options["live"]:
                raise CommandError(
                    "Non-mock providers require --live; no endpoint was contacted."
                )
            if (
                selection.provider == "openai_compatible"
                and not options["authorize_paid"]
            ):
                raise CommandError(
                    "External API calls require explicit --authorize-paid consent."
                )
        if options["authorize_paid"] and not any(
            item.provider == "openai_compatible" for item in selections
        ):
            raise CommandError(
                "--authorize-paid only applies to openai_compatible calls."
            )

    def _plan_calls(self, prepared, selections):
        providers: dict[str, LLMProvider] = {}
        calls = []
        reserved_cost = Decimal()
        try:
            for selection in selections:
                if selection.provider not in providers:
                    providers[selection.provider] = create_provider(selection.provider)
                provider = providers[selection.provider]
                for item in prepared:
                    output_limit = (
                        max_output_tokens(item.input_token_upper_bound)
                        if selection.provider != "mock"
                        else settings.LLM_MAX_TOKENS_PER_COMPANY
                    )
                    reservation = maximum_call_cost(
                        selection.provider,
                        selection.model,
                        item.input_token_upper_bound,
                        output_limit,
                    )
                    reserved_cost += reservation
                    calls.append(
                        PlannedCall(
                            prepared=item,
                            selection=selection,
                            provider=provider,
                            output_token_limit=output_limit,
                            reserved_cost=reservation,
                        )
                    )
        except LLMProviderError:
            self._close_providers(providers)
            raise
        return calls, providers, reserved_cost

    def _check_models(self, selections, providers) -> None:
        for selection in selections:
            providers[selection.provider].check_model_available(selection.model)

    def _execute_calls(
        self,
        calls,
        run,
        source_run,
        *,
        schema_version=SCHEMA_VERSION,
        selected_campaigns=None,
        capabilities=None,
    ):
        selected_campaigns = selected_campaigns or []
        completed = []
        cost_so_far = Decimal()
        for call in calls:
            started = time.monotonic()
            completion = None
            try:
                completion = call.provider.complete(
                    model=call.selection.model,
                    messages=call.prepared.messages,
                    max_output_tokens=call.output_token_limit,
                    json_schema=(
                        hypotheses_v3_json_schema(
                            call.prepared.sources,
                            selected_campaigns,
                            capabilities,
                        )
                        if schema_version == SCHEMA_VERSION_V3
                        else hypotheses_json_schema(call.prepared.sources)
                    ),
                )
                if completion.metrics.get("done_reason") == "length":
                    raise LLMProviderError(
                        "Ollama stopped at the output token limit; "
                        "JSON may be truncated."
                    )
                result = (
                    assemble_hypotheses_v3(
                        completion.content,
                        call.prepared,
                        selected_campaigns=selected_campaigns,
                        capabilities=capabilities,
                    )
                    if schema_version == SCHEMA_VERSION_V3
                    else assemble_hypotheses(completion.content, call.prepared)
                )
                input_tokens, output_tokens, cost, basis = self._usage(
                    call,
                    completion,
                )
                if (
                    call.selection.provider != "mock"
                    and input_tokens + output_tokens
                    > settings.LLM_MAX_TOKENS_PER_COMPANY
                ):
                    raise LLMProviderError(
                        "Provider-reported usage exceeded the per-company token limit."
                    )
                if cost_so_far + cost > settings.LLM_MAX_BUDGET_USD_PER_RUN:
                    raise LLMProviderError(
                        "Provider-reported usage exceeded the remaining run budget."
                    )
            except (LLMProviderError, AnalysisOutputError) as exc:
                if run is not None:
                    self._save_failed_analysis(
                        call,
                        run,
                        source_run,
                        completion,
                        time.monotonic() - started,
                        str(exc),
                    )
                raise

            cost_so_far += cost
            row = None
            if run is not None:
                row = ProspectLLMAnalysis.objects.create(
                    agent_run=run,
                    source_run=source_run,
                    candidate=call.prepared.candidate,
                    provider=call.selection.provider,
                    model=call.selection.model,
                    status=ProspectLLMAnalysis.Status.COMPLETED,
                    input_fingerprint=call.prepared.fingerprint,
                    response_data=result,
                    input_tokens=input_tokens,
                    output_tokens=output_tokens,
                    estimated_cost_usd=cost,
                    cost_basis=basis,
                    duration_ms=int((time.monotonic() - started) * 1000),
                    inference_metrics=completion.metrics,
                )
            completed.append(
                {
                    "id": str(row.pk) if row else "",
                    "candidate": call.prepared.candidate,
                    "provider": call.selection.provider,
                    "model": call.selection.model,
                    "response": result,
                    "input_tokens": input_tokens,
                    "output_tokens": output_tokens,
                    "estimated_cost_usd": cost,
                    "cost_basis": basis,
                }
            )
        return completed

    def _usage(self, call: PlannedCall, completion: LLMCompletion):
        if call.selection.provider == "mock":
            return (
                0,
                0,
                Decimal("0"),
                ProspectLLMAnalysis.CostBasis.MOCK,
            )
        if call.selection.provider == "ollama":
            return (
                completion.input_tokens or 0,
                completion.output_tokens or 0,
                Decimal("0"),
                ProspectLLMAnalysis.CostBasis.LOCAL,
            )
        exact_usage = (
            completion.input_tokens is not None and completion.output_tokens is not None
        )
        input_tokens = (
            completion.input_tokens
            if exact_usage
            else call.prepared.input_token_upper_bound
        )
        output_tokens = (
            completion.output_tokens
            if exact_usage
            else min(
                call.output_token_limit,
                len(completion.content.encode("utf-8")),
            )
        )
        cost = estimated_call_cost(
            call.selection.provider,
            call.selection.model,
            input_tokens,
            output_tokens,
        )
        basis = (
            ProspectLLMAnalysis.CostBasis.PROVIDER_USAGE
            if exact_usage
            else ProspectLLMAnalysis.CostBasis.CONSERVATIVE_ESTIMATE
        )
        return input_tokens, output_tokens, cost, basis

    def _save_failed_analysis(
        self,
        call,
        run,
        source_run,
        completion,
        duration_seconds,
        error,
    ) -> None:
        input_tokens = (completion.input_tokens or 0) if completion else 0
        output_tokens = (completion.output_tokens or 0) if completion else 0
        cost = Decimal("0")
        basis = (
            ProspectLLMAnalysis.CostBasis.MOCK
            if call.selection.provider == "mock"
            else ProspectLLMAnalysis.CostBasis.LOCAL
            if call.selection.provider == "ollama"
            else ProspectLLMAnalysis.CostBasis.CONSERVATIVE_ESTIMATE
        )
        if completion and call.selection.provider == "openai_compatible":
            try:
                input_tokens, output_tokens, cost, basis = self._usage(
                    call,
                    completion,
                )
            except LLMProviderError:
                cost = Decimal("0")
        with transaction.atomic():
            ProspectLLMAnalysis.objects.create(
                agent_run=run,
                source_run=source_run,
                candidate=call.prepared.candidate,
                provider=call.selection.provider,
                model=call.selection.model,
                status=ProspectLLMAnalysis.Status.FAILED,
                input_fingerprint=call.prepared.fingerprint,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                estimated_cost_usd=cost,
                cost_basis=basis,
                duration_ms=int(duration_seconds * 1000),
                inference_metrics=completion.metrics if completion else {},
                error_message=error[:500],
            )

    def _finish_run(self, run, status, *, result=None, error="") -> None:
        run.status = status
        run.finished_at = timezone.now()
        run.error_message = error
        if result is not None:
            run.result_data = result
        run.save(
            update_fields=["status", "finished_at", "error_message", "result_data"]
        )

    def _close_providers(self, providers) -> None:
        for provider in providers.values():
            provider.close()

    def _print_results(self, completed, run) -> None:
        prefix = f"Execution {run.pk}" if run else "Dry-run"
        self.stdout.write(self.style.SUCCESS(f"{prefix}: {len(completed)} analyses"))
        for item in completed:
            response = item["response"]
            hypotheses = response["commercial_hypotheses"]
            self.stdout.write(
                f"\n{item['candidate'].proposed_name} | "
                f"{item['provider']}/{item['model']}"
            )
            if response["schema_version"] == SCHEMA_VERSION_V3:
                opportunity_count = len(hypotheses["campaign_opportunities"])
                solution_count = sum(
                    len(opportunity["solution_ids"])
                    for opportunity in hypotheses["campaign_opportunities"]
                )
                solution_label = "solutions"
            else:
                opportunity_count = len(hypotheses["potential_opportunities"])
                solution_count = len(hypotheses["suggested_odoo_apps"])
                solution_label = "applications"
            self.stdout.write(
                f"Extraits observés: {len(response['observed_facts'])}; "
                f"hypothèses: {opportunity_count}; "
                f"{solution_label}: {solution_count}"
            )
            questions = hypotheses.get("qualification_questions", [])
            if questions:
                self.stdout.write(f"Questions: {' | '.join(questions)}")
            if "commercial_priority" in hypotheses:
                self.stdout.write(
                    f"Priorité suggérée (à vérifier): "
                    f"{hypotheses['commercial_priority']} — "
                    f"{', '.join(hypotheses['priority_reason']['criteria'])}"
                )
            self.stdout.write(
                f"Tokens in/out: {item['input_tokens']}/{item['output_tokens']}; "
                f"coût estimé USD: {item['estimated_cost_usd']} "
                f"({item['cost_basis']})"
            )
