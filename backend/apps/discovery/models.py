import uuid

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator, RegexValidator
from django.db import models

from apps.audit.models import AgentRun
from apps.campaigns.models import Campaign
from apps.companies.enterprise_number import normalize_enterprise_number
from apps.companies.models import Company


class DataSource(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=150)
    source_type = models.CharField(max_length=50)
    base_url = models.URLField(max_length=500, blank=True)
    license_info = models.TextField(blank=True)
    enabled = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name", "id"]

    def __str__(self) -> str:
        return self.name


class SourceRecord(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    company = models.ForeignKey(
        Company,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="source_records",
    )
    source = models.ForeignKey(
        DataSource, on_delete=models.PROTECT, related_name="records"
    )
    external_id = models.CharField(max_length=255, null=True, blank=True)
    url = models.URLField(max_length=1000, blank=True)
    title = models.CharField(max_length=500, blank=True)
    content_hash = models.CharField(max_length=128, blank=True)
    retrieved_at = models.DateTimeField()
    retention_expires_at = models.DateTimeField(null=True, blank=True, db_index=True)
    metadata = models.JSONField(default=dict, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["source", "external_id"],
                condition=models.Q(external_id__isnull=False)
                & ~models.Q(external_id=""),
                name="unique_source_external_id",
            )
        ]
        ordering = ["-retrieved_at"]


class DiscoveryCandidate(models.Model):
    class ReviewStatus(models.TextChoices):
        PENDING = "pending", "Pending"
        ACCEPTED = "accepted", "Accepted"
        REJECTED = "rejected", "Rejected"
        AMBIGUOUS = "ambiguous", "Ambiguous"

    class RelevanceStatus(models.TextChoices):
        UNREVIEWED = "unreviewed", "Unreviewed"
        RELEVANT = "relevant", "Relevant"
        NOT_RELEVANT = "not_relevant", "Not relevant"
        NEEDS_REVIEW = "needs_review", "Needs review"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    agent_run = models.ForeignKey(
        AgentRun,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="discovery_candidates",
    )
    campaign = models.ForeignKey(
        Campaign,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="discovery_candidates",
    )
    source_key = models.CharField(max_length=100)
    source_external_id = models.CharField(max_length=255, blank=True)
    source_url = models.URLField(max_length=1000)
    source_domain = models.CharField(max_length=253, blank=True, db_index=True)
    source_record = models.ForeignKey(
        SourceRecord,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="discovery_candidates",
    )
    title = models.CharField(max_length=500)
    excerpt = models.TextField(blank=True)
    opportunity_type = models.CharField(max_length=50, blank=True, db_index=True)
    observed_fact = models.TextField(blank=True)
    expressed_need = models.TextField(blank=True)
    commercial_hypothesis = models.TextField(blank=True)
    published_at = models.DateTimeField(null=True, blank=True)
    proposed_name = models.CharField(max_length=255, blank=True)
    proposed_enterprise_number = models.CharField(max_length=10, blank=True)
    proposed_location = models.CharField(max_length=100, blank=True)
    proposed_company_domain = models.CharField(max_length=253, blank=True)
    query = models.CharField(max_length=500, blank=True)
    region = models.CharField(max_length=20, blank=True)
    language = models.CharField(max_length=5, blank=True)
    discovered_at = models.DateTimeField()
    retention_expires_at = models.DateTimeField(null=True, blank=True, db_index=True)
    review_status = models.CharField(
        max_length=12,
        choices=ReviewStatus.choices,
        default=ReviewStatus.PENDING,
        db_index=True,
    )
    relevance_status = models.CharField(
        max_length=16,
        choices=RelevanceStatus.choices,
        default=RelevanceStatus.UNREVIEWED,
        db_index=True,
    )
    matched_company = models.ForeignKey(
        Company,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="discovery_candidates",
    )
    match_reason = models.TextField(blank=True)
    provenance_metadata = models.JSONField(default=dict, blank=True)
    fingerprint = models.CharField(max_length=64, unique=True)
    reviewed_at = models.DateTimeField(null=True, blank=True)
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="reviewed_discovery_candidates",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["review_status", "-discovered_at", "id"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(
                    review_status__in=["pending", "accepted", "rejected", "ambiguous"]
                ),
                name="candidate_valid_review_status",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    relevance_status__in=[
                        "unreviewed",
                        "relevant",
                        "not_relevant",
                        "needs_review",
                    ]
                ),
                name="candidate_valid_relevance_status",
            ),
            models.CheckConstraint(
                condition=models.Q(proposed_enterprise_number="")
                | models.Q(proposed_enterprise_number__regex=r"^[0-9]{10}$"),
                name="candidate_bce_canonical",
            ),
            models.CheckConstraint(
                condition=~models.Q(review_status="accepted")
                | models.Q(matched_company__isnull=False),
                name="accepted_candidate_has_company",
            ),
            models.CheckConstraint(
                condition=models.Q(source_record__isnull=True)
                | (
                    ~models.Q(source_key__in=["brave", "simulated-web-search"])
                    & models.Q(opportunity_type__gt="")
                    & models.Q(observed_fact__gt="")
                ),
                name="page_candidate_requires_original_evidence",
            ),
        ]
        indexes = [
            models.Index(
                fields=["campaign", "review_status", "-discovered_at"],
                name="candidate_campaign_review_idx",
            )
        ]

    def __str__(self) -> str:
        return self.proposed_name or self.title

    def clean(self) -> None:
        super().clean()
        if self.source_record_id:
            if self.source_url != self.source_record.url:
                raise ValidationError(
                    {"source_url": "Candidate URL must match its original source."}
                )
            if (
                self.matched_company_id
                and self.source_record.company_id
                and self.matched_company_id != self.source_record.company_id
            ):
                raise ValidationError(
                    {"source_record": "The original source belongs to another company."}
                )
        if self.proposed_enterprise_number:
            try:
                self.proposed_enterprise_number = normalize_enterprise_number(
                    self.proposed_enterprise_number
                )
            except ValidationError as exc:
                raise ValidationError(
                    {"proposed_enterprise_number": exc.messages}
                ) from exc


class DiscoveryPilotUsage(models.Model):
    agent_run = models.OneToOneField(
        AgentRun,
        on_delete=models.CASCADE,
        related_name="discovery_pilot_usage",
    )
    request_attempts = models.PositiveIntegerField(default=0)
    candidates_retained = models.PositiveIntegerField(default=0)
    enrichment_pages_attempted = models.PositiveIntegerField(default=0)
    enrichment_http_requests_attempted = models.PositiveIntegerField(default=0)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self) -> str:
        return f"Discovery pilot usage for {self.agent_run_id}"


class BravePilotBudget(models.Model):
    class Key(models.TextChoices):
        INITIAL_CALIBRATION = (
            "s2-p03-initial-calibration",
            "S2-P03 initial calibration",
        )

    key = models.CharField(max_length=50, choices=Key.choices, primary_key=True)
    request_attempts = models.PositiveIntegerField(default=0)
    candidates_retained = models.PositiveIntegerField(default=0)
    price_per_1000_usd = models.DecimalField(
        max_digits=12,
        decimal_places=6,
        null=True,
        blank=True,
    )
    max_budget_usd = models.DecimalField(
        max_digits=12,
        decimal_places=6,
        null=True,
        blank=True,
    )
    price_reference = models.CharField(max_length=255, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self) -> str:
        return f"Brave pilot budget {self.key}"


class WebsitePilotBudget(models.Model):
    class Key(models.TextChoices):
        S2_P06 = ("s2-p06-website", "S2-P06 website pilot")
        S2_P09 = ("s2-p09-website", "S2-P09 website pilot")
        S2_P12 = ("s2-p12-website", "S2-P12 website pilot")
        S2_P13_RETAIL = ("s2-p13-retail", "S2-P13 retail pilot")
        S2_P13_WHOLESALE = ("s2-p13-wholesale", "S2-P13 wholesale pilot")
        S2_P13_INDUSTRY = ("s2-p13-industry", "S2-P13 industry pilot")
        S2_P18 = ("s2-p18-website", "S2-P18 website pilot")

    key = models.CharField(max_length=50, choices=Key.choices, primary_key=True)
    companies_attempted = models.PositiveIntegerField(default=0)
    pages_attempted = models.PositiveIntegerField(default=0)
    http_requests_attempted = models.PositiveIntegerField(default=0)
    candidates_retained = models.PositiveIntegerField(default=0)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self) -> str:
        return f"Website pilot budget {self.key}"


class WebsitePilotCompanyUsage(models.Model):
    budget = models.ForeignKey(
        WebsitePilotBudget,
        on_delete=models.CASCADE,
        related_name="company_usage",
    )
    company_key = models.CharField(max_length=255)
    pages_attempted = models.PositiveIntegerField(default=0)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["budget", "company_key"],
                name="unique_website_pilot_company_usage",
            )
        ]
        ordering = ["company_key"]

    def __str__(self) -> str:
        return f"Website pilot usage for {self.company_key}"


class ProspectLLMAnalysis(models.Model):
    class Status(models.TextChoices):
        COMPLETED = "completed", "Completed"
        FAILED = "failed", "Failed"

    class CostBasis(models.TextChoices):
        MOCK = "mock", "Mock (not billed)"
        LOCAL = "local", "Local model (no hosted cost)"
        PROVIDER_USAGE = "provider_usage", "Provider-reported usage"
        CONSERVATIVE_ESTIMATE = "conservative_estimate", "Conservative estimate"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    agent_run = models.ForeignKey(
        AgentRun,
        on_delete=models.CASCADE,
        related_name="prospect_llm_analyses",
    )
    source_run = models.ForeignKey(
        AgentRun,
        on_delete=models.CASCADE,
        related_name="prospect_llm_analysis_sources",
    )
    candidate = models.ForeignKey(
        DiscoveryCandidate,
        on_delete=models.CASCADE,
        related_name="llm_analyses",
    )
    provider = models.CharField(max_length=32)
    model = models.CharField(max_length=128)
    status = models.CharField(
        max_length=12,
        choices=Status.choices,
        default=Status.COMPLETED,
    )
    input_fingerprint = models.CharField(max_length=64)
    response_data = models.JSONField(default=dict, blank=True)
    input_tokens = models.PositiveIntegerField(default=0)
    output_tokens = models.PositiveIntegerField(default=0)
    estimated_cost_usd = models.DecimalField(
        max_digits=16,
        decimal_places=10,
        default=0,
    )
    cost_basis = models.CharField(
        max_length=24,
        choices=CostBasis.choices,
        default=CostBasis.MOCK,
    )
    duration_ms = models.PositiveIntegerField(default=0)
    inference_metrics = models.JSONField(default=dict, blank=True)
    error_message = models.CharField(max_length=500, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "candidate__proposed_name", "provider", "model"]
        constraints = [
            models.UniqueConstraint(
                fields=["agent_run", "candidate", "provider", "model"],
                name="unique_candidate_llm_model_per_run",
            ),
            models.CheckConstraint(
                condition=models.Q(status__in=["completed", "failed"]),
                name="prospect_llm_analysis_valid_status",
            ),
        ]
        indexes = [
            models.Index(
                fields=["candidate", "created_at"],
                name="llm_candidate_created_idx",
            )
        ]

    def __str__(self) -> str:
        return f"{self.candidate} - {self.provider}/{self.model}"


class CommercialReviewEvent(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        ACCEPTED = "accepted", "Accepted"
        REJECTED = "rejected", "Rejected"
        NEEDS_RESEARCH = "needs_research", "Needs research"

    class Priority(models.TextChoices):
        UNSET = "unset", "Not set"
        HIGH = "high", "High"
        MEDIUM = "medium", "Medium"
        LOW = "low", "Low"

    class IdentityStatus(models.TextChoices):
        UNVERIFIED = "unverified", "Unverified"
        CONFIRMED = "confirmed", "Confirmed by reviewer"
        CONTESTED = "contested", "Contested by reviewer"

    candidate = models.ForeignKey(
        DiscoveryCandidate, on_delete=models.CASCADE, related_name="commercial_reviews"
    )
    reviewer = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="commercial_review_events",
    )
    status = models.CharField(max_length=20, choices=Status.choices)
    priority = models.CharField(max_length=10, choices=Priority.choices)
    identity_status = models.CharField(max_length=12, choices=IdentityStatus.choices)
    identity_url = models.URLField(max_length=1000, blank=True)
    note = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [
            models.Index(
                fields=["candidate", "-created_at", "-id"],
                name="commercial_review_latest_idx",
            )
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(
                    status__in=["pending", "accepted", "rejected", "needs_research"]
                ),
                name="commercial_review_valid_status",
            ),
            models.CheckConstraint(
                condition=models.Q(priority__in=["unset", "high", "medium", "low"]),
                name="commercial_review_valid_priority",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    identity_status__in=["unverified", "confirmed", "contested"]
                ),
                name="commercial_review_valid_identity",
            ),
        ]


class SourceRetentionPolicy(models.Model):
    source_key = models.CharField(max_length=100, unique=True)
    approved = models.BooleanField(default=False)
    approval_reference = models.CharField(max_length=255, blank=True)
    approved_at = models.DateTimeField(null=True, blank=True)
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="approved_source_retention_policies",
    )
    search_results_retention_days = models.PositiveIntegerField(
        null=True,
        blank=True,
        validators=[MinValueValidator(1)],
    )
    result_urls_retention_days = models.PositiveIntegerField(
        null=True,
        blank=True,
        validators=[MinValueValidator(1)],
    )
    result_titles_retention_days = models.PositiveIntegerField(
        null=True,
        blank=True,
        validators=[MinValueValidator(1)],
    )
    result_excerpts_retention_days = models.PositiveIntegerField(
        null=True,
        blank=True,
        validators=[MinValueValidator(1)],
    )
    fingerprints_retention_days = models.PositiveIntegerField(
        null=True,
        blank=True,
        validators=[MinValueValidator(1)],
    )
    source_records_retention_days = models.PositiveIntegerField(
        null=True,
        blank=True,
        validators=[MinValueValidator(1)],
    )
    page_content_retention_days = models.PositiveIntegerField(
        null=True,
        blank=True,
        validators=[MinValueValidator(1)],
    )
    facts_retention_days = models.PositiveIntegerField(
        null=True,
        blank=True,
        validators=[MinValueValidator(1)],
    )
    signals_retention_days = models.PositiveIntegerField(
        null=True,
        blank=True,
        validators=[MinValueValidator(1)],
    )
    signal_evidence_retention_days = models.PositiveIntegerField(
        null=True,
        blank=True,
        validators=[MinValueValidator(1)],
    )
    company_data_retention_days = models.PositiveIntegerField(
        null=True,
        blank=True,
        validators=[MinValueValidator(1)],
    )
    technical_metadata_retention_days = models.PositiveIntegerField(
        null=True,
        blank=True,
        validators=[MinValueValidator(1)],
    )
    audit_metadata_retention_days = models.PositiveIntegerField(
        null=True,
        blank=True,
        validators=[MinValueValidator(1)],
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["source_key"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(source_key__regex=r"^[a-z0-9][a-z0-9_-]*$"),
                name="retention_source_key_canonical",
            ),
            *[
                models.CheckConstraint(
                    condition=models.Q(**{f"{field}__isnull": True})
                    | models.Q(**{f"{field}__gte": 1}),
                    name=f"ret_policy_{short}_positive",
                )
                for field, short in (
                    ("search_results_retention_days", "search"),
                    ("result_urls_retention_days", "result_urls"),
                    ("result_titles_retention_days", "result_titles"),
                    ("result_excerpts_retention_days", "result_excerpts"),
                    ("fingerprints_retention_days", "fingerprints"),
                    ("source_records_retention_days", "records"),
                    ("page_content_retention_days", "pages"),
                    ("facts_retention_days", "facts"),
                    ("signals_retention_days", "signals"),
                    ("signal_evidence_retention_days", "evidence"),
                    ("company_data_retention_days", "company"),
                    ("technical_metadata_retention_days", "technical"),
                    ("audit_metadata_retention_days", "audit"),
                )
            ],
        ]

    def clean(self) -> None:
        super().clean()
        self.source_key = self.source_key.strip().casefold()
        if self.approved and not self.approval_reference.strip():
            raise ValidationError(
                {"approval_reference": "Approved policies need a review reference."}
            )
        if self.approved and not any(
            getattr(self, field)
            for field in (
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
        ):
            raise ValidationError(
                "An approved policy must define at least one retention period."
            )

    def __str__(self) -> str:
        return self.source_key


class RetentionPurgeRun(models.Model):
    class Status(models.TextChoices):
        RUNNING = "running", "Running"
        SUCCEEDED = "succeeded", "Succeeded"
        FAILED = "failed", "Failed"
        SKIPPED = "skipped", "Skipped"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    status = models.CharField(max_length=10, choices=Status.choices)
    dry_run = models.BooleanField(default=True)
    started_at = models.DateTimeField(auto_now_add=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    counts = models.JSONField(default=dict, blank=True)
    failure_message = models.CharField(max_length=500, blank=True)

    class Meta:
        ordering = ["-started_at"]


class BraveRequestAttempt(models.Model):
    class Status(models.TextChoices):
        STARTED = "started", "Started"
        COMPLETED = "completed", "Completed"
        FAILED = "failed", "Failed"

    usage = models.ForeignKey(
        DiscoveryPilotUsage,
        on_delete=models.CASCADE,
        related_name="brave_request_attempts",
    )
    campaign_segment = models.CharField(max_length=20)
    query_fingerprint = models.CharField(max_length=64)
    status = models.CharField(
        max_length=10,
        choices=Status.choices,
        default=Status.STARTED,
    )
    response_status = models.PositiveSmallIntegerField(null=True, blank=True)
    started_at = models.DateTimeField(auto_now_add=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["started_at", "id"]
        indexes = [
            models.Index(
                fields=["usage", "started_at"],
                name="brave_attempt_usage_idx",
            )
        ]


class EstablishmentUnit(models.Model):
    establishment_number = models.CharField(
        max_length=10,
        unique=True,
        validators=[RegexValidator(r"^[0-9]{10}$")],
    )
    company = models.ForeignKey(
        Company,
        on_delete=models.CASCADE,
        related_name="establishment_units",
    )
    address = models.CharField(max_length=500, blank=True)
    postal_code = models.CharField(max_length=20, blank=True)
    region = models.CharField(max_length=30, blank=True)
    is_active = models.BooleanField(null=True, blank=True)
    nace_codes = models.JSONField(default=list, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["establishment_number"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(establishment_number__regex=r"^[0-9]{10}$"),
                name="establishment_number_canonical",
            )
        ]

    def __str__(self) -> str:
        return self.establishment_number


class OdooExportBatch(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)


class OdooPreparation(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    created_at = models.DateTimeField(auto_now_add=True)


class OdooExportPreview(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    preparation = models.ForeignKey(
        OdooPreparation, on_delete=models.CASCADE, related_name="items"
    )
    requested_company_id = models.UUIDField()
    company = models.ForeignKey(Company, on_delete=models.CASCADE, null=True)
    candidate = models.ForeignKey(DiscoveryCandidate, on_delete=models.CASCADE, null=True)
    analysis = models.ForeignKey(ProspectLLMAnalysis, on_delete=models.CASCADE, null=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    content = models.JSONField(default=dict)
    duplicates = models.JSONField(default=list)
    target_fingerprint = models.CharField(max_length=64, blank=True)
    tag_ids = models.JSONField(default=list)
    assignment = models.JSONField(default=dict)
    sections = models.JSONField(default=dict)
    blockers = models.JSONField(default=list)
    status = models.CharField(max_length=20, default="queued")
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField(db_index=True)


class OdooExport(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    company = models.OneToOneField(Company, on_delete=models.PROTECT)
    candidate = models.ForeignKey(DiscoveryCandidate, on_delete=models.SET_NULL, null=True)
    analysis = models.ForeignKey(ProspectLLMAnalysis, on_delete=models.SET_NULL, null=True)
    batch = models.ForeignKey(OdooExportBatch, on_delete=models.PROTECT, related_name="items")
    status = models.CharField(max_length=16, default="queued")
    content = models.JSONField(default=dict)
    approved_duplicate_ids = models.JSONField(default=list)
    approved_tag_ids = models.JSONField(default=list)
    approved_assignment = models.JSONField(default=dict)
    target_fingerprint = models.CharField(max_length=64)
    odoo_id = models.PositiveBigIntegerField(null=True, blank=True)
    error = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
