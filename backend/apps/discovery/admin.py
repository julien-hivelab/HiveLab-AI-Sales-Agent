from django.contrib import admin, messages
from django.db.models import Q
from django.utils import timezone

from apps.discovery.candidates import CandidateReviewError, review_candidate
from apps.discovery.models import (
    DiscoveryCandidate,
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
