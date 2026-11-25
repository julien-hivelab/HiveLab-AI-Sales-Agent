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
