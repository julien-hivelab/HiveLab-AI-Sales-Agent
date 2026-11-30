from collections import Counter

from django.db import transaction
from django.db.models import (
    BooleanField,
    Case,
    Count,
    Exists,
    F,
    Func,
    IntegerField,
    OuterRef,
    Prefetch,
    Q,
    Subquery,
    Value,
    When,
)
from django.db.models.functions import Cast, Coalesce
from django.middleware.csrf import get_token
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django_filters.rest_framework import DjangoFilterBackend
from rest_framework import filters, generics, serializers, status
from rest_framework.permissions import BasePermission
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.campaigns.models import Campaign
from apps.companies.models import Company
from apps.discovery.llm.campaign_capabilities import load_campaign_capabilities
from apps.discovery.llm.service import AnalysisInputError
from apps.discovery.models import (
    CommercialReviewEvent,
    DiscoveryCandidate,
    ProspectLLMAnalysis,
)

REAL_ANCHORS = ("s2p19-company",)
REAL_EXPIRY_REQUIRED_SOURCES = (*REAL_ANCHORS, "website")
SIMULATED_ANCHORS = ("simulated-s2p19-company",)
ANALYSIS_SCHEMAS = ("commercial_hypotheses_v2_1", "commercial_hypotheses_v3")


class CommercialPermission(BasePermission):
    def has_permission(self, request, view):
        user = request.user
        if not user.is_authenticated or not user.has_perms(
            [
                "companies.view_company",
                "discovery.view_discoverycandidate",
                "discovery.view_prospectllmanalysis",
            ]
        ):
            return False
        return request.method in ("GET", "HEAD", "OPTIONS") or user.has_perm(
            "discovery.change_discoverycandidate"
        )


def commercial_candidates(*, include_simulated=True):
    eligible_sources = Q(source_key__in=(*REAL_ANCHORS, "persisted-website-facts"))
    eligible_sources |= Q(source_key="website", observed_fact__gt="")
    if include_simulated:
        eligible_sources |= Q(
            source_key__in=(*SIMULATED_ANCHORS, "simulated-persisted-website-facts")
        )
        eligible_sources |= Q(source_key="simulated_website", observed_fact__gt="")
    latest_review = CommercialReviewEvent.objects.filter(
        candidate_id=OuterRef("pk")
    ).order_by("-created_at", "-id")
    return (
        DiscoveryCandidate.objects.filter(
            eligible_sources,
            matched_company__isnull=False,
        )
        .exclude(
            source_key__in=REAL_EXPIRY_REQUIRED_SOURCES,
            retention_expires_at__isnull=True,
        )
        .filter(
            Q(retention_expires_at__isnull=True)
            | Q(retention_expires_at__gt=timezone.now())
        )
        .select_related("matched_company", "campaign")
        .annotate(
            human_status=Coalesce(
                Subquery(latest_review.values("status")[:1]), Value("pending")
            ),
            human_priority=Coalesce(
                Subquery(latest_review.values("priority")[:1]), Value("unset")
            ),
        )
    )


def company_summary(candidates):
    statuses = {candidate.human_status for candidate in candidates}
    priorities = {candidate.human_priority for candidate in candidates}
    return {
        "human_status": next(iter(statuses)) if len(statuses) == 1 else "mixed",
        "human_priority": next(iter(priorities)) if len(priorities) == 1 else "mixed",
    }


def campaign_info(candidate):
    if not candidate.campaign_id:
        return None
    return {
        "id": str(candidate.campaign_id),
        "name": candidate.campaign.name,
        "segment": candidate.campaign.segment,
    }


def campaign_assessments(candidates):
    assessments = []
    seen = set()
    for candidate in candidates:
        s2p19 = (candidate.provenance_metadata or {}).get("s2p19") or {}
        for item in s2p19.get("campaign_assessments", []):
            key = (
                str(candidate.id),
                item.get("campaign_id"),
                item.get("segment"),
            )
            if key not in seen:
                assessments.append({**item, "candidate_id": str(candidate.id)})
                seen.add(key)
    return assessments


def candidate_campaigns(candidates):
    values = {}
    for candidate in candidates:
        campaign = campaign_info(candidate)
        if campaign:
            values[campaign["segment"]] = campaign
        s2p19 = (candidate.provenance_metadata or {}).get("s2p19") or {}
        for assessment in s2p19.get("campaign_assessments", []):
            segment = assessment.get("segment")
            if segment in Campaign.Segment.values and segment not in values:
                values[segment] = {
                    "id": str(assessment.get("campaign_id") or segment),
                    "name": segment,
                    "segment": segment,
                }
    return sorted(values.values(), key=lambda item: (item["segment"], item["id"]))


class AssessmentHasSegment(Func):
    output_field = BooleanField()

    def as_postgresql(self, compiler, connection, **extra_context):
        field, params = compiler.compile(self.source_expressions[0])
        segment, segment_params = compiler.compile(self.source_expressions[1])
        path = f"{field}->'s2p19'->'campaign_assessments'"
        return (
            "EXISTS (SELECT 1 FROM jsonb_array_elements("
            f"CASE WHEN jsonb_typeof({path}) = 'array' THEN {path} "
            "ELSE '[]'::jsonb END) AS assessment "
            f"WHERE assessment->>'segment' = {segment})",
            (*params, *params, *segment_params),
        )

    def as_sqlite(self, compiler, connection, **extra_context):
        field, params = compiler.compile(self.source_expressions[0])
        segment, segment_params = compiler.compile(self.source_expressions[1])
        path = "'$.s2p19.campaign_assessments'"
        return (
            "EXISTS (SELECT 1 FROM json_each("
            f"CASE WHEN json_type({field}, {path}) = 'array' "
            f"THEN json_extract({field}, {path}) ELSE '[]' END) AS assessment "
            "WHERE assessment.type = 'object' "
            f"AND json_extract(assessment.value, '$.segment') = {segment})",
            (*params, *params, *segment_params),
        )


def annotate_campaigns(queryset, candidates):
    annotations = {}
    for segment in Campaign.Segment.values:
        matching = candidates.filter(matched_company_id=OuterRef("pk")).filter(
            Q(campaign__segment=segment)
            | Q(AssessmentHasSegment(F("provenance_metadata"), Value(segment)))
        )
        annotations[f"has_campaign_{segment}"] = Exists(matching)
    queryset = queryset.annotate(**annotations)
    count = sum(
        (
            Case(
                When(**{f"has_campaign_{segment}": True}, then=Value(1)),
                default=Value(0),
                output_field=IntegerField(),
            )
            for segment in Campaign.Segment.values
        ),
        Value(0),
    )
    return queryset.annotate(campaign_count=count)


class CompanyListSerializer(serializers.ModelSerializer):
    id = serializers.UUIDField(read_only=True)
    name = serializers.CharField()
    enterprise_number = serializers.CharField(allow_null=True)
    campaign_count = serializers.SerializerMethodField()
    candidate_count = serializers.SerializerMethodField()
    candidate_ids = serializers.SerializerMethodField()
    campaigns = serializers.SerializerMethodField()
    campaign_assessments = serializers.SerializerMethodField()
    human_status = serializers.SerializerMethodField()
    human_priority = serializers.SerializerMethodField()
    is_simulated = serializers.BooleanField()
    analysis_count = serializers.IntegerField(read_only=True)
    latest_analysis_at = serializers.DateTimeField(read_only=True, allow_null=True)
    historical_fit_score = serializers.IntegerField(read_only=True, allow_null=True)
    odoo_export = serializers.SerializerMethodField()

    class Meta:
        model = Company
        fields = (
            "id",
            "name",
            "enterprise_number",
            "region",
            "is_simulated",
            "candidate_count",
            "candidate_ids",
            "campaign_count",
            "campaigns",
            "campaign_assessments",
            "human_status",
            "human_priority",
            "analysis_count",
            "latest_analysis_at",
            "historical_fit_score",
            "odoo_export",
        )

    def get_candidates(self, obj):
        return obj.commercial_candidates

    def get_candidate_count(self, obj):
        return len(self.get_candidates(obj))

    def get_candidate_ids(self, obj):
        return [str(candidate.id) for candidate in self.get_candidates(obj)]

    def get_campaigns(self, obj):
        return candidate_campaigns(self.get_candidates(obj))

    def get_campaign_count(self, obj):
        return len(self.get_campaigns(obj))

    def get_campaign_assessments(self, obj):
        return campaign_assessments(self.get_candidates(obj))

    def get_human_status(self, obj):
        return company_summary(self.get_candidates(obj))["human_status"]

    def get_human_priority(self, obj):
        return company_summary(self.get_candidates(obj))["human_priority"]

    def get_odoo_export(self, obj):
        return odoo_export_summary(obj, self.context["request"])


def odoo_export_summary(company, request):
    if not (
        request.user.is_staff
        and request.user.has_perm("discovery.change_discoverycandidate")
    ):
        return None
    from apps.api.odoo import item_data
    from apps.discovery.models import OdooExport

    try:
        item = company.odooexport
    except OdooExport.DoesNotExist:
        return None
    data = item_data(item)
    return {key: data[key] for key in ("status", "odoo_id", "odoo_url")}


class SessionView(APIView):
    permission_classes = [CommercialPermission]

    def get(self, request):
        return Response(
            {
                "username": request.user.get_username(),
                "can_review": request.user.has_perm(
                    "discovery.change_discoverycandidate"
                ),
                "can_export_odoo": bool(
                    request.user.is_staff
                    and request.user.has_perm("discovery.change_discoverycandidate")
                ),
                "csrf_token": get_token(request._request),
            }
        )


class DashboardView(APIView):
    permission_classes = [CommercialPermission]

    def get(self, request):
        candidates = commercial_candidates(include_simulated=False).filter(
            matched_company__is_simulated=False
        )
        companies = Company.objects.filter(
            is_simulated=False, discovery_candidates__in=candidates
        ).distinct()
        statuses_by_company = {}
        for item in candidates.values("matched_company_id", "human_status").distinct():
            statuses_by_company.setdefault(item["matched_company_id"], set()).add(
                item["human_status"]
            )
        status_counts = Counter(
            next(iter(values)) if len(values) == 1 else "mixed"
            for values in statuses_by_company.values()
        )
        annotated_companies = annotate_campaigns(companies, candidates)
        sector_counts = {
            segment: annotated_companies.filter(
                **{f"has_campaign_{segment}": True}
            ).count()
            for segment in Campaign.Segment.values
        }
        return Response(
            {
                "companies": Company.objects.filter(is_simulated=False).count(),
                "candidates": companies.count(),
                "statuses": [
                    {"human_status": value, "count": count}
                    for value, count in sorted(status_counts.items())
                ],
                "regions": list(
                    companies.values("region")
                    .annotate(count=Count("id", distinct=True))
                    .order_by("region")
                ),
                "sectors": [
                    {"campaign__segment": value, "count": count}
                    for value, count in sorted(sector_counts.items())
                    if count
                ],
            }
        )


class StableOrderingFilter(filters.OrderingFilter):
    def get_ordering(self, request, queryset, view):
        ordering = super().get_ordering(request, queryset, view)
        if ordering and not any(field.lstrip("-") == "id" for field in ordering):
            ordering = [*ordering, "id"]
        if not ordering:
            return ordering
        nullable = {"historical_fit_score", "latest_analysis_at"}
        return [
            (
                F(field.lstrip("-")).desc(nulls_last=True)
                if field.startswith("-")
                else F(field).asc(nulls_last=True)
            )
            if field.lstrip("-") in nullable
            else field
            for field in ordering
        ]


class ProspectListView(generics.ListAPIView):
    permission_classes = [CommercialPermission]
    serializer_class = CompanyListSerializer
    filter_backends = [DjangoFilterBackend, filters.SearchFilter, StableOrderingFilter]
    search_fields = ["name", "enterprise_number"]
    ordering_fields = [
        "name",
        "enterprise_number",
        "region",
        "candidate_count",
        "campaign_count",
        "analysis_count",
        "latest_analysis_at",
        "historical_fit_score",
    ]
    ordering = ["name", "id"]

    def get_queryset(self):
        candidates = commercial_candidates()
        qs = (
            Company.objects.filter(discovery_candidates__in=candidates)
            .select_related("odooexport")
            .annotate(
                candidate_count=Count(
                    "discovery_candidates",
                    filter=Q(discovery_candidates__in=candidates),
                    distinct=True,
                ),
            )
            .distinct()
        )
        qs = annotate_campaigns(qs, candidates)
        analyses = ProspectLLMAnalysis.objects.filter(
            candidate__in=candidates,
            candidate__matched_company_id=OuterRef("pk"),
            status=ProspectLLMAnalysis.Status.COMPLETED,
            response_data__schema_version__in=ANALYSIS_SCHEMAS,
        ).order_by()
        analysis_count = (
            analyses.values("candidate__matched_company_id")
            .annotate(total=Count("id"))
            .values("total")
        )
        latest_analysis = analyses.order_by("-created_at", "-id")
        historical_fit = (
            candidates.filter(
                matched_company_id=OuterRef("pk"),
                campaign__isnull=False,
                source_key__in=(
                    "persisted-website-facts",
                    "simulated-persisted-website-facts",
                ),
                provenance_metadata__fit_score__regex=r"^(100|[1-9]?[0-9])$",
            )
            .annotate(score=Cast("provenance_metadata__fit_score", IntegerField()))
            .order_by("id")
        )
        qs = qs.annotate(
            analysis_count=Coalesce(
                Subquery(analysis_count[:1], output_field=IntegerField()), Value(0)
            ),
            latest_analysis_at=Subquery(latest_analysis.values("created_at")[:1]),
            historical_fit_score=Case(
                When(
                    candidate_count=1,
                    then=Subquery(historical_fit.values("score")[:1]),
                ),
                default=Value(None),
                output_field=IntegerField(),
            ),
        )
        sector = self.request.query_params.get("sector")
        if sector:
            if sector not in Campaign.Segment.values:
                return qs.none()
            qs = qs.filter(**{f"has_campaign_{sector}": True})
        region = self.request.query_params.get("region")
        if region:
            qs = qs.filter(region=region)
        status_filter = self.request.query_params.get("status")
        priority_filter = self.request.query_params.get("priority")
        if status_filter and status_filter != "mixed":
            qs = qs.filter(
                discovery_candidates__in=candidates.filter(human_status=status_filter)
            )
        if priority_filter and priority_filter != "mixed":
            qs = qs.filter(
                discovery_candidates__in=candidates.filter(
                    human_priority=priority_filter
                )
            )
        if status_filter == "mixed" or priority_filter == "mixed":
            # Mixed is a company-level display summary, not an individual review.
            ids = [
                company.pk
                for company in qs.prefetch_related(
                    Prefetch(
                        "discovery_candidates",
                        queryset=candidates,
                        to_attr="commercial_candidates",
                    )
                )
                if (
                    status_filter != "mixed"
                    or company_summary(company.commercial_candidates)["human_status"]
                    == "mixed"
                )
                and (
                    priority_filter != "mixed"
                    or company_summary(company.commercial_candidates)["human_priority"]
                    == "mixed"
                )
            ]
            qs = qs.filter(pk__in=ids)
        return qs.prefetch_related(
            Prefetch(
                "discovery_candidates",
                queryset=candidates.order_by(
                    "campaign__segment", "source_key", "-discovered_at", "id"
                ),
                to_attr="commercial_candidates",
            )
        )


def review_data(event):
    return {
        "status": event.status,
        "priority": event.priority,
        "identity_status": event.identity_status,
        "identity_url": event.identity_url,
        "note": event.note,
        "reviewer": event.reviewer.get_username(),
        "created_at": event.created_at,
    }


def analysis_data(candidate):
    analyses = candidate.llm_analyses.filter(
        status=ProspectLLMAnalysis.Status.COMPLETED,
        response_data__schema_version__in=ANALYSIS_SCHEMAS,
    ).order_by("-created_at", "-id")
    return [
        {
            "response_data": analysis.response_data,
            "created_at": analysis.created_at,
            "provider": analysis.provider,
            "model": analysis.model,
            "schema_version": analysis.response_data.get("schema_version"),
        }
        for analysis in analyses
    ]


def exact_analysis_eligibility(candidate):
    provenance = candidate.provenance_metadata or {}
    s2p19 = provenance.get("s2p19") or {}
    eligible = s2p19.get("analysis_eligible")
    if isinstance(eligible, bool):
        return eligible
    has_fact = s2p19.get("has_exploitable_website_fact")
    if isinstance(has_fact, bool):
        return has_fact
    return None


def candidate_data(candidate):
    company = candidate.matched_company
    reviews = list(candidate.commercial_reviews.select_related("reviewer"))
    current = (
        review_data(reviews[0])
        if reviews
        else {
            "status": "pending",
            "priority": "unset",
            "identity_status": "unverified",
            "identity_url": "",
            "note": "",
            "reviewer": None,
            "created_at": None,
        }
    )
    website = company.website or candidate.source_url
    if current["identity_url"] != website:
        current["identity_status"] = "unverified"
    provenance = candidate.provenance_metadata or {}
    is_anchor = candidate.source_key in (*REAL_ANCHORS, *SIMULATED_ANCHORS)
    eligibility = exact_analysis_eligibility(candidate) if is_anchor else None
    analyses = analysis_data(candidate)
    observations = []
    fact_sources = []
    for analysis in analyses:
        observations.extend(analysis["response_data"].get("observed_facts", []))
        fact_sources.extend(analysis["response_data"].get("fact_sources", []))
    if candidate.observed_fact:
        observations.insert(
            0,
            {
                "source_id": f"candidate:{candidate.id}",
                "kind": "candidate_evidence",
                "excerpt": candidate.observed_fact,
                "source_url": candidate.source_url,
                "verification_status": "unverified",
            },
        )
    return {
        "id": str(candidate.id),
        "source_key": candidate.source_key,
        "source_url": candidate.source_url,
        "title": candidate.title,
        "observed_fact": candidate.observed_fact,
        "opportunity_type": candidate.opportunity_type,
        "discovery_status": candidate.review_status,
        "relevance_status": candidate.relevance_status,
        "campaign": campaign_info(candidate),
        "agent_run_id": str(candidate.agent_run_id) if candidate.agent_run_id else None,
        "provenance_metadata": provenance,
        "campaign_assessments": (provenance.get("s2p19") or {}).get(
            "campaign_assessments", []
        ),
        "evidence_quality": (provenance.get("s2p19") or {}).get("evidence_quality"),
        "intent_status": (provenance.get("s2p19") or {}).get("intent_status"),
        "has_exploitable_website_fact": eligibility,
        "live_analysis_eligible": eligibility,
        "analysis_eligibility": (
            "eligible"
            if eligibility is True
            else "no_exploitable_website_fact"
            if eligibility is False
            else "not_checked"
            if is_anchor
            else "not_applicable"
        ),
        "observed_facts": observations,
        "fact_sources": fact_sources,
        "analyses": analyses,
        "review": current,
        "review_history": [review_data(event) for event in reviews],
    }


class ProspectDetailView(APIView):
    permission_classes = [CommercialPermission]

    def get(self, request, pk):
        company = get_object_or_404(
            Company.objects.filter(
                discovery_candidates__in=commercial_candidates()
            ).select_related("odooexport").distinct(),
            pk=pk,
        )
        candidates = list(
            commercial_candidates()
            .filter(matched_company=company)
            .select_related("campaign")
            .prefetch_related("commercial_reviews__reviewer")
            .order_by("campaign__segment", "source_key", "-discovered_at", "id")
        )
        try:
            capabilities = load_campaign_capabilities()
            solution_catalog = {
                "version": capabilities.version,
                "labels": capabilities.solutions,
            }
        except AnalysisInputError:
            solution_catalog = None
        return Response(
            {
                "id": str(company.id),
                "name": company.name,
                "enterprise_number": company.enterprise_number,
                "region": company.region,
                "nace_codes": company.nace_codes,
                "website": company.website,
                "is_active": company.is_active,
                "is_simulated": company.is_simulated,
                "record_status": (
                    "simulated"
                    if company.is_simulated
                    else "persisted_company_record_not_independently_verified"
                ),
                "campaigns": candidate_campaigns(candidates),
                "campaign_assessments": campaign_assessments(candidates),
                "candidates": [candidate_data(candidate) for candidate in candidates],
                "solution_catalog": solution_catalog,
                "odoo_export": odoo_export_summary(company, request),
            }
        )


class ReviewInput(serializers.Serializer):
    status = serializers.ChoiceField(
        choices=CommercialReviewEvent.Status.choices, required=False
    )
    priority = serializers.ChoiceField(
        choices=CommercialReviewEvent.Priority.choices, required=False
    )
    identity_status = serializers.ChoiceField(
        choices=CommercialReviewEvent.IdentityStatus.choices, required=False
    )
    note = serializers.CharField(
        max_length=4000, allow_blank=False, required=False, trim_whitespace=True
    )

    def validate(self, attrs):
        unknown = set(self.initial_data) - set(self.fields)
        if unknown:
            raise serializers.ValidationError({"unknown_fields": sorted(unknown)})
        if not attrs:
            raise serializers.ValidationError("Provide at least one review field.")
        return attrs


class ProspectReviewView(APIView):
    permission_classes = [CommercialPermission]

    def post(self, request, pk):
        serializer = ReviewInput(data=request.data)
        serializer.is_valid(raise_exception=True)
        with transaction.atomic():
            candidate = get_object_or_404(
                commercial_candidates()
                .select_for_update(of=("self",))
                .select_related("matched_company"),
                pk=pk,
            )
            previous = candidate.commercial_reviews.first()
            website = candidate.matched_company.website or candidate.source_url
            current_identity = (
                previous.identity_status
                if previous and previous.identity_url == website
                else CommercialReviewEvent.IdentityStatus.UNVERIFIED
            )
            values = serializer.validated_data
            identity = values.get("identity_status", current_identity)
            if identity != "unverified" and not website:
                raise serializers.ValidationError(
                    {"identity_status": "A website is required."}
                )
            event = CommercialReviewEvent.objects.create(
                candidate=candidate,
                reviewer=request.user,
                status=values.get("status", previous.status if previous else "pending"),
                priority=values.get(
                    "priority", previous.priority if previous else "unset"
                ),
                identity_status=identity,
                identity_url=website if identity != "unverified" else "",
                note=values.get("note", ""),
            )
        return Response(review_data(event), status=status.HTTP_201_CREATED)
