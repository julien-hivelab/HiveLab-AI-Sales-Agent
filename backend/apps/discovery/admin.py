import json

from django.contrib import admin, messages
from django.db.models import Q
from django.utils import timezone
from django.utils.html import format_html_join

from apps.discovery.candidates import CandidateReviewError, review_candidate
from apps.discovery.models import (
    DiscoveryCandidate,
    ProspectLLMAnalysis,
    RetentionPurgeRun,
    SourceRetentionPolicy,
)


@admin.register(DiscoveryCandidate)
class DiscoveryCandidateAdmin(admin.ModelAdmin):
    list_display = (
        "proposed_name",
        "campaign",
        "review_status",
        "relevance_status",
        "source_domain",
        "opportunity_type",
        "matched_company",
        "discovered_at",
    )
    list_filter = (
        "campaign",
        "review_status",
        "relevance_status",
        "source_key",
        "region",
        "opportunity_type",
    )
    search_fields = (
        "proposed_name",
        "title",
        "source_domain",
        "source_url",
        "query",
    )
    readonly_fields = (
        "id",
        "agent_run",
        "campaign",
        "source_key",
        "source_external_id",
        "source_url",
        "source_domain",
        "source_record",
        "title",
        "excerpt",
        "opportunity_type",
        "observed_fact",
        "expressed_need",
        "commercial_hypothesis",
        "published_at",
        "query",
        "region",
        "language",
        "discovered_at",
        "retention_expires_at",
        "review_status",
        "matched_company",
        "match_reason",
        "provenance_metadata",
        "fingerprint",
        "reviewed_at",
        "reviewed_by",
        "created_at",
        "updated_at",
    )
    fields = readonly_fields + (
        "relevance_status",
        "proposed_name",
        "proposed_enterprise_number",
        "proposed_location",
        "proposed_company_domain",
    )
    actions = (
        "accept_candidates",
        "reject_candidates",
        "mark_candidates_ambiguous",
    )

    @admin.action(description="Accept selected candidates")
    def accept_candidates(self, request, queryset):
        self._review_selected(
            request,
            queryset,
            DiscoveryCandidate.ReviewStatus.ACCEPTED,
        )

    @admin.action(description="Reject selected candidates")
    def reject_candidates(self, request, queryset):
        self._review_selected(
            request,
            queryset,
            DiscoveryCandidate.ReviewStatus.REJECTED,
        )

    @admin.action(description="Mark selected candidates ambiguous")
    def mark_candidates_ambiguous(self, request, queryset):
        self._review_selected(
            request,
            queryset,
            DiscoveryCandidate.ReviewStatus.AMBIGUOUS,
        )

    def _review_selected(self, request, queryset, action):
        succeeded = 0
        failures = []
        for candidate_id in queryset.values_list("pk", flat=True).iterator():
            try:
                review_candidate(
                    candidate_id=str(candidate_id),
                    action=action,
                    reviewer=request.user,
                )
            except CandidateReviewError as exc:
                failures.append(str(exc))
            else:
                succeeded += 1
        if succeeded:
            self.message_user(
                request,
                f"{succeeded} candidate(s) updated.",
                level=messages.SUCCESS,
            )
        for error in dict.fromkeys(failures):
            self.message_user(request, error, level=messages.ERROR)

    def has_add_permission(self, request):
        return False

    def get_queryset(self, request):
        return (
            super()
            .get_queryset(request)
            .filter(
                Q(retention_expires_at__isnull=True)
                | Q(retention_expires_at__gt=timezone.now())
            )
        )


@admin.register(ProspectLLMAnalysis)
class ProspectLLMAnalysisAdmin(admin.ModelAdmin):
    list_display = (
        "candidate",
        "provider",
        "model",
        "status",
        "input_tokens",
        "output_tokens",
        "estimated_cost_usd",
        "cost_basis",
        "created_at",
    )
    list_filter = ("provider", "model", "status", "cost_basis")
    search_fields = (
        "candidate__proposed_name",
        "candidate__proposed_enterprise_number",
    )
    readonly_fields = (
        "id",
        "agent_run",
        "source_run",
        "candidate",
        "provider",
        "model",
        "status",
        "input_fingerprint",
        "input_tokens",
        "output_tokens",
        "estimated_cost_usd",
        "cost_basis",
        "duration_ms",
        "inference_metrics",
        "error_message",
        "created_at",
        "report_display",
    )
    fields = readonly_fields

    @admin.display(description="Prospect analysis")
    def report_display(self, obj):
        response = obj.response_data
        if response.get("schema_version") in {
            "commercial_hypotheses_v2",
            "commercial_hypotheses_v2_1",
        }:
            hypotheses = response["commercial_hypotheses"]
            priority_reason = hypotheses["priority_reason"]
            if response["schema_version"] == "commercial_hypotheses_v2_1":
                labels = {
                    "operational_fit": "Adéquation opérationnelle potentielle",
                    "sales_channel_fit": "Adéquation potentielle des canaux de vente",
                    "product_fit": "Adéquation potentielle des produits",
                    "limited_evidence": "Preuves limitées",
                    "unverified_identity": "Identité à vérifier",
                }
                priority_reason = {
                    **priority_reason,
                    "criteria_labels": [
                        labels[criterion] for criterion in priority_reason["criteria"]
                    ],
                }
            sections = (
                ("Données BCE persistées et statut du lien site", response["company"]),
                (
                    "Références BCE",
                    [
                        source
                        for source in response["fact_sources"]
                        if source["kind"] != "website_fact"
                    ],
                ),
                (
                    "Observé : extraits et sources à vérifier",
                    response["observed_facts"],
                ),
                (
                    "Hypothèses commerciales non vérifiées",
                    hypotheses["potential_opportunities"],
                ),
                (
                    "Applications Odoo conditionnelles",
                    hypotheses["suggested_odoo_apps"],
                ),
                ("Questions de qualification", hypotheses["qualification_questions"]),
                (
                    "Priorité suggérée, non vérifiée",
                    {
                        "priority": hypotheses["commercial_priority"],
                        "reason": priority_reason,
                    },
                ),
                ("Informations manquantes", hypotheses["missing_information"]),
            )
        else:
            sections = (
                (
                    "Observé : extraits automatiques à vérifier",
                    response.get("observed_facts", []),
                ),
                ("Faits vérifiés", response.get("verified_facts", [])),
                ("Inféré : synthèse à vérifier", response.get("business_summary", {})),
                ("Inféré : modèle économique", response.get("business_model", {})),
                ("Inféré : processus", response.get("relevant_processes", [])),
                (
                    "Inféré : besoins potentiels",
                    response.get("potential_pain_points", []),
                ),
                ("Inféré : hypothèses", response.get("hypotheses", [])),
                ("Inféré : solutions possibles", response.get("solutions", [])),
                (
                    "Questions de qualification",
                    response.get("first_contact_questions", []),
                ),
                (
                    "Confiance, recommandation et informations inconnues",
                    {
                        "confidence": response.get("confidence"),
                        "reason": response.get("confidence_reason"),
                        "human_recommendation": response.get("human_recommendation"),
                        "missing_information": response.get("missing_information", []),
                    },
                ),
            )
        return format_html_join(
            "",
            "<section><h3>{}</h3><pre>{}</pre></section>",
            (
                (
                    label,
                    json.dumps(content, ensure_ascii=False, indent=2),
                )
                for label, content in sections
            ),
        )

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(SourceRetentionPolicy)
class SourceRetentionPolicyAdmin(admin.ModelAdmin):
    list_display = (
        "source_key",
        "approved",
        "approval_reference",
        "search_results_retention_days",
        "result_urls_retention_days",
        "result_titles_retention_days",
        "result_excerpts_retention_days",
        "fingerprints_retention_days",
        "source_records_retention_days",
        "page_content_retention_days",
        "facts_retention_days",
        "signals_retention_days",
        "signal_evidence_retention_days",
        "company_data_retention_days",
        "technical_metadata_retention_days",
        "audit_metadata_retention_days",
    )
    list_filter = ("approved",)
    search_fields = ("source_key", "approval_reference")
    readonly_fields = ("approved_at", "approved_by", "created_at", "updated_at")

    def save_model(self, request, obj, form, change):
        if obj.approved:
            obj.approved_at = timezone.now()
            obj.approved_by = request.user
        super().save_model(request, obj, form, change)


@admin.register(RetentionPurgeRun)
class RetentionPurgeRunAdmin(admin.ModelAdmin):
    list_display = ("started_at", "status", "dry_run", "finished_at")
    list_filter = ("status", "dry_run")
    readonly_fields = (
        "id",
        "status",
        "dry_run",
        "started_at",
        "finished_at",
        "counts",
        "failure_message",
    )
    fields = readonly_fields

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
