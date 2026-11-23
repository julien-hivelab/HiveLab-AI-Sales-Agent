from django.contrib import admin, messages
from django.db.models import Q
from django.utils import timezone

from apps.discovery.candidates import CandidateReviewError, review_candidate
from apps.discovery.models import DiscoveryCandidate


@admin.register(DiscoveryCandidate)
class DiscoveryCandidateAdmin(admin.ModelAdmin):
    list_display = (
        "proposed_name",
        "campaign",
        "review_status",
        "source_domain",
        "matched_company",
        "discovered_at",
    )
    list_filter = ("campaign", "review_status", "source_key", "region")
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
        "title",
        "excerpt",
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
