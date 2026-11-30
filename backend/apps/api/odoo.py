from datetime import timedelta

from django.conf import settings
from django.db import IntegrityError, transaction
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import serializers, status
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.api.commercial import CommercialPermission, commercial_candidates
from apps.companies.models import Company
from apps.discovery.models import (
    OdooExport,
    OdooExportBatch,
    OdooExportPreview,
    OdooPreparation,
    ProspectLLMAnalysis,
)
from apps.discovery.odoo_export import (
    dispatch_batch,
    dispatch_preparation,
    evidence_hash,
    is_accepted,
)
from apps.discovery.odoo_service import OdooClient, OdooError


class OdooPermission(CommercialPermission):
    def has_permission(self, request, view):
        return bool(request.user.is_staff and super().has_permission(request, view))


class ContentSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=255)
    description = serializers.CharField(max_length=30000, allow_blank=True)
    contact_name = serializers.CharField(
        max_length=255, allow_blank=True, required=False
    )
    email_from = serializers.EmailField(allow_blank=True, required=False)
    phone = serializers.CharField(max_length=100, allow_blank=True, required=False)
    website = serializers.URLField(max_length=500, allow_blank=True, required=False)
    email_subject = serializers.CharField(
        max_length=500, allow_blank=True, required=False
    )
    email_body = serializers.CharField(
        max_length=20000, allow_blank=True, required=False
    )


class PrepareInput(serializers.Serializer):
    company_ids = serializers.ListField(
        child=serializers.UUIDField(), min_length=1, max_length=100
    )

    def validate_company_ids(self, value):
        if len(set(value)) != len(value):
            raise serializers.ValidationError("Company IDs must be unique.")
        return value


class ItemInput(serializers.Serializer):
    preview_id = serializers.UUIDField()
    company_id = serializers.UUIDField()
    candidate_id = serializers.UUIDField()
    content = ContentSerializer()
    approved = serializers.BooleanField()
    confirm_duplicate = serializers.BooleanField(default=False)
    confirmed_partner_id = serializers.IntegerField(
        min_value=1, allow_null=True, required=False, default=None
    )
    duplicate_refs = serializers.ListField(
        child=serializers.RegexField(r"^(crm\.lead|res\.partner):[1-9][0-9]*$"),
        required=False,
        default=list,
    )

    def validate(self, attrs):
        if not attrs["approved"]:
            raise serializers.ValidationError("Explicit human approval is required.")
        if attrs["duplicate_refs"] and not attrs["confirm_duplicate"]:
            raise serializers.ValidationError("Duplicate confirmation is required.")
        if attrs["confirmed_partner_id"] and not attrs["confirm_duplicate"]:
            raise serializers.ValidationError("Partner confirmation is required.")
        return attrs


class BatchInput(serializers.Serializer):
    items = ItemInput(many=True, min_length=1, max_length=100)

    def validate_items(self, items):
        ids = [item["company_id"] for item in items]
        if len(ids) != len(set(ids)):
            raise serializers.ValidationError("Company IDs must be unique.")
        return items


def item_data(item):
    url = None
    if item.odoo_id:
        try:
            client = OdooClient()
            if client.fingerprint == item.target_fingerprint:
                url = client.lead_url(item.odoo_id)
        except OdooError:
            pass
    return {
        "id": str(item.pk),
        "company_id": str(item.company_id),
        "candidate_id": str(item.candidate_id) if item.candidate_id else None,
        "status": item.status,
        "odoo_id": item.odoo_id,
        "odoo_url": url,
        "error": item.error,
    }


def batch_data(batch):
    items = [item_data(item) for item in batch.items.order_by("created_at", "id")]
    statuses = {item["status"] for item in items}
    if statuses & {"sending"}:
        state = "running"
    elif statuses & {"queued"}:
        state = "pending"
    elif statuses & {"failed", "uncertain"}:
        state = "attention"
    else:
        state = "completed"
    return {"id": str(batch.pk), "status": state, "items": items}


def latest_analysis(company):
    return (
        ProspectLLMAnalysis.objects.filter(
            candidate__in=commercial_candidates(include_simulated=False),
            candidate__matched_company=company,
            status="completed",
            response_data__schema_version="commercial_hypotheses_v3",
        )
        .select_related("candidate")
        .order_by("-created_at", "-id")
        .first()
    )


def reviewed_preview(data, company, user, client):
    analysis = latest_analysis(company)
    if not analysis or analysis.candidate_id != data["candidate_id"]:
        raise serializers.ValidationError("Eligible analysis changed; prepare again.")
    preview = OdooExportPreview.objects.filter(
        pk=data["preview_id"],
        created_by=user,
        company=company,
        candidate=analysis.candidate,
        analysis=analysis,
        expires_at__gt=timezone.now(),
        status__in=["ready", "blocked"],
    ).first()
    if not preview or not preview.content:
        raise serializers.ValidationError("Prepare a fresh preview first.")
    checks = preview.sections.get("_odoo_checks", {})
    if not isinstance(checks, dict) or any(
        checks.get(name) is not True for name in ("duplicates", "tags", "assignment")
    ):
        raise serializers.ValidationError(
            "Odoo checks are incomplete; resolve blockers and prepare again."
        )
    if preview.sections.get("_evidence_hash") != evidence_hash(analysis):
        raise serializers.ValidationError("Evidence changed; prepare again.")
    if preview.target_fingerprint != client.fingerprint:
        raise serializers.ValidationError("Odoo target changed; prepare again.")
    if set(data["duplicate_refs"]) != {
        f"{row['model']}:{row['id']}" for row in preview.duplicates
    }:
        raise serializers.ValidationError(
            "Duplicate confirmation must match the preview."
        )
    partner_id = data["confirmed_partner_id"]
    if partner_id:
        exact_partners = [
            row["id"]
            for row in preview.duplicates
            if row["model"] == "res.partner" and row.get("exact_vat") is True
        ]
        if exact_partners != [partner_id]:
            raise serializers.ValidationError(
                "A unique exact VAT match is required for partner assignment."
            )
        if not any(
            row["id"] == partner_id
            and row.get("model") == "res.partner"
            and row.get("active") is True
            for row in preview.duplicates
        ):
            raise serializers.ValidationError("The matched partner must be active.")
    if not is_accepted(analysis.candidate_id):
        raise serializers.ValidationError("Accepted human review required.")
    return analysis, preview


class PrepareView(APIView):
    permission_classes = [OdooPermission]

    def post(self, request):
        serializer = PrepareInput(data=request.data)
        serializer.is_valid(raise_exception=True)
        with transaction.atomic():
            preparation = OdooPreparation.objects.create(created_by=request.user)
            items = [
                OdooExportPreview(
                    preparation=preparation,
                    requested_company_id=company_id,
                    created_by=request.user,
                    expires_at=timezone.now() + timedelta(hours=24),
                )
                for company_id in serializer.validated_data["company_ids"]
            ]
            OdooExportPreview.objects.bulk_create(items)
            dispatch_preparation([str(item.pk) for item in items])
        return Response(preparation_data(preparation), status=status.HTTP_202_ACCEPTED)


def preparation_data(preparation):
    items = list(preparation.items.order_by("created_at", "id"))
    existing = {
        row.company_id: row
        for row in OdooExport.objects.filter(
            company_id__in=[item.requested_company_id for item in items]
        ).only("id", "company_id", "batch_id", "status")
    }
    statuses = {item.status for item in items}
    state = (
        "running"
        if "processing" in statuses
        else "pending"
        if "queued" in statuses
        else "completed"
    )
    return {
        "id": str(preparation.pk),
        "status": state,
        "items": [
            {
                "preview_id": str(item.pk),
                "company_id": str(item.requested_company_id),
                "candidate_id": str(item.candidate_id) if item.candidate_id else None,
                "status": item.status,
                "blockers": item.blockers,
                "duplicates": item.duplicates,
                "duplicates_checked": (
                    item.sections.get("_odoo_checks", {}).get("duplicates") is True
                ),
                "content": item.content or None,
                "sections": (
                    {
                        key: value
                        for key, value in item.sections.items()
                        if not key.startswith("_")
                    }
                    or None
                ),
                "existing_export": (
                    {
                        "id": str(existing[item.requested_company_id].pk),
                        "batch_id": str(existing[item.requested_company_id].batch_id),
                        "status": existing[item.requested_company_id].status,
                    }
                    if item.requested_company_id in existing
                    else None
                ),
            }
            for item in items
        ],
    }


class PreparationView(APIView):
    permission_classes = [OdooPermission]

    def get(self, request, pk):
        preparation = get_object_or_404(OdooPreparation, pk=pk, created_by=request.user)
        return Response(preparation_data(preparation))


class PreparationRetryView(APIView):
    permission_classes = [OdooPermission]

    def post(self, request, pk):
        ids = serializers.ListField(
            child=serializers.UUIDField(), min_length=1, max_length=100
        ).run_validation(request.data.get("item_ids"))
        with transaction.atomic():
            preparation = get_object_or_404(
                OdooPreparation.objects.select_for_update(),
                pk=pk,
                created_by=request.user,
            )
            items = list(preparation.items.select_for_update().filter(pk__in=ids))
            if len(items) != len(set(ids)) or any(
                item.expires_at <= timezone.now()
                or not (
                    item.status == "queued"
                    or (
                        item.status == "blocked"
                        and item.blockers == ["Preparation dispatch failed."]
                    )
                )
                for item in items
            ):
                return Response({"detail": "Items cannot be retried."}, status=400)
            preparation.items.filter(pk__in=ids, status="blocked").update(
                status="queued", blockers=[]
            )
            dispatch_preparation([str(item_id) for item_id in ids])
        return Response(preparation_data(preparation), status=status.HTTP_202_ACCEPTED)


class BatchesView(APIView):
    permission_classes = [OdooPermission]

    def post(self, request):
        serializer = BatchInput(data=request.data)
        serializer.is_valid(raise_exception=True)
        if not settings.ODOO_EXPORT_ENABLED:
            return Response({"detail": "Odoo export is disabled."}, status=400)
        try:
            client = OdooClient()
            with transaction.atomic():
                batch = OdooExportBatch.objects.create(created_by=request.user)
                for data in serializer.validated_data["items"]:
                    company = get_object_or_404(
                        Company.objects.select_for_update(),
                        pk=data["company_id"],
                        is_simulated=False,
                    )
                    analysis, preview = reviewed_preview(
                        data, company, request.user, client
                    )
                    OdooExport.objects.create(
                        company=company,
                        candidate=analysis.candidate,
                        analysis=analysis,
                        batch=batch,
                        content={
                            **data["content"],
                            "_confirmed_partner_id": data["confirmed_partner_id"],
                            "_evidence_hash": evidence_hash(analysis),
                        },
                        target_fingerprint=client.fingerprint,
                        approved_duplicate_ids=[
                            f"{row['model']}:{row['id']}" for row in preview.duplicates
                        ],
                        approved_tag_ids=preview.tag_ids,
                        approved_assignment=preview.assignment,
                    )
                dispatch_batch(batch.pk)
        except OdooError:
            return Response({"detail": "Odoo configuration is invalid."}, status=400)
        except IntegrityError:
            return Response(
                {"detail": "An export already exists for a company."}, status=409
            )
        return Response(batch_data(batch), status=status.HTTP_202_ACCEPTED)


class BatchView(APIView):
    permission_classes = [OdooPermission]

    def get(self, request, pk):
        return Response(batch_data(get_object_or_404(OdooExportBatch, pk=pk)))


class RetryView(APIView):
    permission_classes = [OdooPermission]

    def post(self, request, pk):
        field = serializers.ListField(
            child=serializers.UUIDField(), min_length=1, max_length=100
        )
        ids = field.run_validation(request.data.get("item_ids"))
        updates = ItemInput(many=True).run_validation(request.data.get("updates", []))
        update_map = {data["company_id"]: data for data in updates}
        if len(update_map) != len(updates):
            raise serializers.ValidationError("Company IDs must be unique.")
        with transaction.atomic():
            batch = get_object_or_404(
                OdooExportBatch.objects.select_for_update(), pk=pk
            )
            items = list(batch.items.select_for_update().filter(pk__in=ids))
            if len(items) != len(set(ids)) or any(
                item.status not in {"queued", "failed", "sending", "uncertain"}
                for item in items
            ):
                return Response({"detail": "Items cannot be retried."}, status=400)
            if set(update_map) - {item.company_id for item in items}:
                raise serializers.ValidationError(
                    "Updated company is not in this retry."
                )
            if update_map:
                try:
                    client = OdooClient()
                except OdooError:
                    raise serializers.ValidationError(
                        "Odoo configuration is invalid."
                    ) from None
                for item in items:
                    data = update_map.get(item.company_id)
                    if not data:
                        continue
                    if item.status != "failed":
                        raise serializers.ValidationError(
                            "Only failed items can be edited."
                        )
                    analysis, preview = reviewed_preview(
                        data, item.company, request.user, client
                    )
                    item.candidate = analysis.candidate
                    item.analysis = analysis
                    item.content = {
                        **data["content"],
                        "_confirmed_partner_id": data["confirmed_partner_id"],
                        "_evidence_hash": evidence_hash(analysis),
                    }
                    item.target_fingerprint = client.fingerprint
                    item.approved_duplicate_ids = [
                        f"{row['model']}:{row['id']}" for row in preview.duplicates
                    ]
                    item.approved_tag_ids = preview.tag_ids
                    item.approved_assignment = preview.assignment
                    item.save(
                        update_fields=[
                            "candidate",
                            "analysis",
                            "content",
                            "target_fingerprint",
                            "approved_duplicate_ids",
                            "approved_tag_ids",
                            "approved_assignment",
                        ]
                    )
            batch.items.filter(pk__in=ids, status="failed").update(
                status="queued", error=""
            )
            batch.items.filter(pk__in=ids, status="queued").update(error="")
            dispatch_batch(batch.pk, [str(item_id) for item_id in ids])
        return Response(batch_data(batch), status=status.HTTP_202_ACCEPTED)


class CompanyExportView(APIView):
    permission_classes = [OdooPermission]

    def get(self, request, pk):
        get_object_or_404(Company, pk=pk)
        item = OdooExport.objects.filter(company_id=pk).first()
        return Response(
            item_data(item)
            if item
            else {
                "company_id": str(pk),
                "status": "not_exported",
                "odoo_id": None,
                "odoo_url": None,
            }
        )
