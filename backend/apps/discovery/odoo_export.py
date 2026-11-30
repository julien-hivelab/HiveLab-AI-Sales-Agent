import hashlib
import json

import httpx
from django.conf import settings
from django.db import transaction
from django.utils import timezone
from django.utils.html import escape

from apps.discovery.llm.providers import LLMProviderError
from apps.discovery.models import OdooExport, OdooExportPreview, ProspectLLMAnalysis
from apps.discovery.odoo_service import OdooClient, OdooError
from config.celery import app


def marker(item):
    return f"HIVELAB-EXPORT-{item.id}"


def review_blockers(candidate_id):
    from apps.api.commercial import commercial_candidates

    candidate = (
        commercial_candidates(include_simulated=False).filter(pk=candidate_id).first()
    )
    if not candidate:
        return ["Reviewed prospect is no longer eligible."]
    reviews = list(
        commercial_candidates(include_simulated=False)
        .filter(matched_company_id=candidate.matched_company_id)
        .prefetch_related("commercial_reviews")
    )
    selected = None
    conflict = False
    for prospect in reviews:
        latest = next(iter(prospect.commercial_reviews.all()), None)
        if prospect.pk == candidate.pk:
            selected = latest
        if latest and (
            latest.status == "rejected" or latest.identity_status == "contested"
        ):
            conflict = True
    blockers = []
    if not selected or selected.status != "accepted":
        blockers.append("Accepted human review is required for the analyzed candidate.")
    if conflict:
        blockers.append(
            "Conflicting company reviews or contested identity require review."
        )
    return blockers


def is_accepted(candidate_id):
    return not review_blockers(candidate_id)


def evidence_hash(analysis):
    return hashlib.sha256(
        json.dumps(analysis.response_data, sort_keys=True, ensure_ascii=False).encode(
            "utf-8"
        )
    ).hexdigest()


def content_cache_key(analysis):
    payload = {
        "content_prompt_version": 2,
        "analysis": analysis.response_data,
        "model": settings.LLM_MODEL,
        "provider": settings.LLM_PROVIDER,
        "language": settings.ODOO_EMAIL_LANGUAGE or settings.LLM_OUTPUT_LANGUAGE,
        "signature": settings.ODOO_SIGNATURE,
    }
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()


def generate_preview(
    preview, analysis, company, client, duplicates, tags, assignment, checks, blockers
):
    from apps.api.odoo import latest_analysis
    from apps.discovery.odoo_content import generate_commercial_content

    with transaction.atomic():
        analysis = ProspectLLMAnalysis.objects.select_for_update().get(pk=analysis.pk)
        latest = latest_analysis(company)
        if not latest or latest.pk != analysis.pk:
            raise OdooError("Eligible analysis changed; prepare again.")
        cache_key = content_cache_key(analysis)
        cached = (
            OdooExportPreview.objects.filter(
                analysis=analysis,
                created_by=preview.created_by,
                expires_at__gt=timezone.now(),
                sections___cache_key=cache_key,
                status__in=["ready", "blocked"],
            )
            .exclude(pk=preview.pk)
            .order_by("-created_at")
            .first()
        )
        if cached and cached.content and cached.sections.get("summary"):
            sections = cached.sections
            subject = cached.content["email_subject"]
            body = cached.content["email_body"]
        else:
            generated = generate_commercial_content(
                analysis.response_data,
                language=settings.ODOO_EMAIL_LANGUAGE or None,
                signature=settings.ODOO_SIGNATURE,
            )
            sections = {**generated.sections, "_cache_key": cache_key}
            subject = generated.email_subject
            body = generated.email_body
        preview.company = company
        preview.candidate = analysis.candidate
        preview.analysis = analysis
        preview.duplicates = duplicates
        preview.target_fingerprint = client.fingerprint
        preview.tag_ids = tags
        preview.assignment = assignment
        preview.content = {
            "name": company.name,
            "description": sections["summary"],
            "contact_name": "",
            "email_from": "",
            "phone": "",
            "website": company.website or "",
            "email_subject": subject,
            "email_body": body,
        }
        preview.sections = sections
        preview.sections["_evidence_hash"] = evidence_hash(analysis)
        preview.sections["_odoo_checks"] = checks
        preview.blockers = [*blockers, *review_blockers(analysis.candidate_id)]
        if not settings.ODOO_EXPORT_ENABLED:
            preview.blockers.append("Odoo export is disabled.")
        preview.status = "blocked" if preview.blockers else "ready"
        preview.save()


@app.task(name="apps.discovery.tasks.prepare_odoo_item_task")
def prepare_odoo_item_task(preview_id):
    if not OdooExportPreview.objects.filter(pk=preview_id, status="queued").update(
        status="processing"
    ):
        return
    preview = OdooExportPreview.objects.get(pk=preview_id)
    try:
        from apps.api.odoo import latest_analysis
        from apps.companies.models import Company

        company = Company.objects.filter(
            pk=preview.requested_company_id, is_simulated=False
        ).first()
        existing = OdooExport.objects.filter(
            company_id=preview.requested_company_id
        ).first()
        if existing and existing.status != "failed":
            preview.candidate_id = existing.candidate_id
            preview.status = (
                "already_exported"
                if existing.status == "succeeded"
                else "uncertain"
                if existing.status in {"sending", "uncertain"}
                else "blocked"
            )
            preview.blockers = ["An export already exists for this company."]
        elif not company:
            preview.status = "blocked"
            preview.blockers = ["Company unavailable or simulated."]
        else:
            analysis = latest_analysis(company)
            if not analysis:
                preview.status = "blocked"
                preview.blockers = ["No eligible completed v3 analysis."]
            else:
                client = OdooClient()
                try:
                    duplicates = client.duplicates(company, {})
                except Exception:
                    preview.status = "blocked"
                    preview.blockers = [
                        "Duplicate lookup failed; duplicates are unknown."
                    ]
                    preview.save()
                    return
                checks = {"duplicates": True, "tags": True, "assignment": True}
                blockers = []
                try:
                    tags = client.tag_ids(analysis)
                except Exception:
                    checks["tags"] = False
                    tags = []
                    blockers.append("Odoo tags are missing or could not be verified.")
                try:
                    assignment = client.assignment()
                except Exception:
                    checks["assignment"] = False
                    assignment = {}
                    blockers.append("Odoo assignment could not be verified.")
                preview.company = company
                preview.candidate = analysis.candidate
                preview.analysis = analysis
                preview.duplicates = duplicates
                preview.sections = {"_odoo_checks": checks}
                preview.blockers = blockers
                if settings.LLM_PROVIDER != "ollama":
                    raise OdooError("The configured content provider must be Ollama.")
                generate_preview(
                    preview,
                    analysis,
                    company,
                    client,
                    duplicates,
                    tags,
                    assignment,
                    checks,
                    blockers,
                )
                return
    except OdooError as exc:
        preview.status = "blocked"
        preview.blockers = [*preview.blockers, str(exc)]
    except LLMProviderError as exc:
        preview.status = "blocked"
        message = (
            "Ollama content generation timed out."
            if isinstance(exc.__cause__, httpx.TimeoutException)
            else "Ollama content generation failed; check the local model."
        )
        preview.blockers = [*preview.blockers, message]
    except Exception:
        preview.status = "blocked"
        preview.blockers = [
            *preview.blockers,
            "Preparation failed; check Odoo access, tags and local model.",
        ]
    preview.save()


def dispatch_preparation(preview_ids):
    def enqueue():
        for preview_id in preview_ids:
            try:
                prepare_odoo_item_task.delay(preview_id)
            except Exception:
                OdooExportPreview.objects.filter(pk=preview_id, status="queued").update(
                    status="blocked", blockers=["Preparation dispatch failed."]
                )

    transaction.on_commit(enqueue)


def export_item(item_id):
    item = OdooExport.objects.select_related("company", "candidate").get(pk=item_id)
    if item.status in {"sending", "uncertain"}:
        try:
            client = OdooClient()
            if client.fingerprint != item.target_fingerprint:
                raise OdooError("Odoo target changed.")
            found = client.reconcile(marker(item))
            if found:
                OdooExport.objects.filter(
                    pk=item.pk, status__in=["sending", "uncertain"]
                ).update(status="succeeded", odoo_id=found, error="")
            else:
                OdooExport.objects.filter(
                    pk=item.pk, status__in=["sending", "uncertain"]
                ).update(
                    status="uncertain",
                    error="No definitive match; create outcome remains uncertain.",
                )
        except Exception:
            OdooExport.objects.filter(
                pk=item.pk, status__in=["sending", "uncertain"]
            ).update(
                status="uncertain",
                error="Reconciliation failed; create outcome remains uncertain.",
            )
        return
    if item.status != "queued":
        return
    try:
        if not settings.ODOO_EXPORT_ENABLED:
            raise OdooError("Odoo export is disabled.")
        client = OdooClient()
        if client.fingerprint != item.target_fingerprint:
            raise OdooError("Odoo target changed.")
        from apps.api.commercial import commercial_candidates

        if (
            not commercial_candidates(include_simulated=False)
            .filter(pk=item.candidate_id, matched_company=item.company)
            .exists()
            or item.company.is_simulated
            or not item.analysis_id
            or item.analysis.candidate_id != item.candidate_id
            or item.analysis.status != "completed"
            or item.analysis.response_data.get("schema_version")
            != "commercial_hypotheses_v3"
        ):
            raise OdooError("Prospect is no longer eligible.")
        if not is_accepted(item.candidate_id):
            raise OdooError("An accepted human review is required.")
        if item.content.get("_evidence_hash") != evidence_hash(item.analysis):
            raise OdooError("Evidence changed; a new human review is required.")
        from apps.discovery.odoo_content import render_reviewed_content

        try:
            description = render_reviewed_content(
                item.analysis.response_data,
                summary=item.content["description"],
                email_subject=item.content.get("email_subject", ""),
                email_body=item.content.get("email_body", ""),
            )
        except Exception:
            raise OdooError("Reviewed content is invalid or unavailable.") from None
        fields = client.fields("crm.lead")
        if not {"name", "description", "id"}.issubset(set(fields)):
            raise OdooError("Required Odoo lead fields unavailable.")
        tag_ids = client.tag_ids(item.analysis)
        if tag_ids != item.approved_tag_ids:
            raise OdooError("Odoo tags changed; a new human review is required.")
        assignment = client.assignment()
        if assignment != item.approved_assignment:
            raise OdooError("Odoo assignment changed; a new human review is required.")
        duplicates = client.duplicates(item.company, item.content)
        if not {f"{row['model']}:{row['id']}" for row in duplicates}.issubset(
            set(item.approved_duplicate_ids)
        ):
            raise OdooError("Duplicates changed; a new human review is required.")
        partner_id = item.content.get("_confirmed_partner_id")
        if partner_id:
            exact_partners = [
                row["id"]
                for row in duplicates
                if row["model"] == "res.partner" and row.get("exact_vat") is True
            ]
            if (
                exact_partners != [partner_id]
                or "partner_id" not in fields
                or not any(
                    row["id"] == partner_id
                    and row["model"] == "res.partner"
                    and row.get("active") is True
                    for row in duplicates
                )
            ):
                raise OdooError("Confirmed partner match changed or is unavailable.")
    except OdooError as exc:
        OdooExport.objects.filter(pk=item.pk, status="queued").update(
            status="failed", error=str(exc)
        )
        return

    # Persist the irreversible-attempt boundary before making the network call.
    if not OdooExport.objects.filter(pk=item.pk, status="queued").update(
        status="sending", error=""
    ):
        return
    content = item.content
    description += "<p>" + escape(marker(item)) + "</p>"
    values = {
        "name": content["name"],
        "description": description,
        "contact_name": content.get("contact_name", ""),
        "email_from": content.get("email_from", ""),
        "phone": content.get("phone", ""),
        "website": content.get("website", ""),
        "partner_name": item.company.name,
        "street": item.company.address,
        "zip": item.company.postal_code,
        "tag_ids": [[6, 0, tag_ids]],
        **assignment,
    }
    if partner_id:
        values["partner_id"] = partner_id
    type_field = fields.get("type", {})
    if isinstance(type_field, dict) and any(
        option[0] == "lead" for option in type_field.get("selection", [])
    ):
        values["type"] = "lead"
    values = {key: value for key, value in values.items() if key in fields}
    try:
        odoo_id = client.call("crm.lead", "create", {"vals_list": [values]})
        if isinstance(odoo_id, list) and len(odoo_id) == 1:
            odoo_id = odoo_id[0]
        if isinstance(odoo_id, bool) or not isinstance(odoo_id, int) or odoo_id <= 0:
            raise OdooError("Create outcome is uncertain.")
    except Exception:
        OdooExport.objects.filter(pk=item.pk, status="sending").update(
            status="uncertain",
            error="Create outcome uncertain; reconcile before retry.",
        )
        return
    OdooExport.objects.filter(pk=item.pk, status__in=["sending", "uncertain"]).update(
        status="succeeded", odoo_id=odoo_id, error=""
    )


@app.task(name="apps.discovery.tasks.export_odoo_batch_task")
def export_odoo_batch_task(batch_id, item_ids=None):
    statuses = ["queued", "uncertain"]
    if item_ids is not None:
        statuses.append("sending")
    query = OdooExport.objects.filter(batch_id=batch_id, status__in=statuses)
    if item_ids is not None:
        query = query.filter(pk__in=item_ids)
    ids = list(query.order_by("created_at", "id").values_list("id", flat=True))
    for item_id in ids:
        export_item(item_id)


def dispatch_batch(batch_id, item_ids=None):
    def enqueue():
        ids = item_ids
        if ids is None:
            ids = [
                str(item_id)
                for item_id in OdooExport.objects.filter(batch_id=batch_id).values_list(
                    "id", flat=True
                )
            ]
        for item_id in ids:
            try:
                export_odoo_batch_task.delay(str(batch_id), [item_id])
            except Exception:
                # The broker outcome may be ambiguous; retry dispatch is safe.
                OdooExport.objects.filter(pk=item_id, status="queued").update(
                    error="Dispatch failed; retry this queued item."
                )

    transaction.on_commit(enqueue)
