import hashlib
import json
from datetime import date
from pathlib import Path
from typing import Any

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from apps.audit.models import AgentRun
from apps.companies.models import Company
from apps.companies.services import CompanyService
from apps.discovery.bce_csv import (
    BCE_CSV_FORMAT,
    BCE_OPEN_DATA_FORMAT,
    BceCsvCompanySource,
    BceCsvEntry,
    BceCsvError,
    BceOpenDataCompanySource,
    _matches_regions,
)
from apps.discovery.models import DataSource, EstablishmentUnit, SourceRecord
from apps.discovery.retention import (
    BCE_RETENTION_CATEGORIES,
    BCE_SOURCE_RECORD_CATEGORIES,
    get_approved_policy,
    require_bce_open_data_reuse_approval,
    retention_expiry,
)
from apps.discovery.schemas import (
    CandidateCompany,
    CandidateEstablishmentUnit,
    DiscoveryRegion,
)
from apps.discovery.services import upsert_establishment_unit

WORKFLOW_TYPE = "bce_csv_import"
TARGET_REGIONS = {DiscoveryRegion.WALLONIA, DiscoveryRegion.BRUSSELS}


class BceCsvImportService:
    def run(
        self,
        path: str | Path,
        *,
        source_file_id: str | None = None,
        source_date: date | None = None,
        encoding: str = "utf-8-sig",
        source_format: str = BCE_CSV_FORMAT,
        enterprise_numbers: list[str] | None = None,
        postal_code_regions: dict[str, DiscoveryRegion] | None = None,
        batch_size: int = 100,
        limit: int | None = None,
        dry_run: bool = False,
        resume: bool = False,
        local_prototype: bool = False,
    ) -> tuple[AgentRun, dict[str, Any]]:
        if local_prototype and not settings.DEBUG:
            raise BceCsvError("Local prototype import is allowed only in DEBUG mode.")
        max_companies = settings.DISCOVERY_MAX_COMPANIES
        if source_format == BCE_OPEN_DATA_FORMAT:
            max_companies = min(max_companies, settings.DISCOVERY_PILOT_MAX_COMPANIES)
        limit = max_companies if limit is None else limit
        if batch_size < 1 or batch_size > max_companies:
            raise BceCsvError(
                f"Batch size must be between 1 and DISCOVERY_MAX_COMPANIES "
                f"({max_companies})."
            )
        if limit < 1 or limit > max_companies:
            raise BceCsvError(
                f"Limit must be between 1 and DISCOVERY_MAX_COMPANIES "
                f"({max_companies})."
            )

        source = _build_source(
            path,
            source_format=source_format,
            source_file_id=source_file_id,
            source_date=source_date,
            encoding=encoding,
            enterprise_numbers=enterprise_numbers,
            postal_code_regions=postal_code_regions,
        )
        retention_policy = None
        if not dry_run:
            retention_policy = get_approved_policy(
                "bce-csv",
                BCE_RETENTION_CATEGORIES,
            )
            if source_format == BCE_OPEN_DATA_FORMAT:
                if not local_prototype:
                    require_bce_open_data_reuse_approval()
        run_input = {
            "source_file_id": source.file.source_file_id,
            "source_date": source.file.source_date.isoformat(),
            "source_file_sha256": source.file.sha256,
            "path_name": source.file.path.name,
            "format": source.format,
            "encoding": encoding,
            "batch_size": batch_size,
            "limit": limit,
            "regions": sorted(region.value for region in TARGET_REGIONS),
            "dry_run": dry_run,
            "local_prototype": local_prototype,
            "enterprise_numbers": list(getattr(source, "enterprise_numbers", ())),
            "postal_code_regions_sha256": _region_mapping_hash(postal_code_regions),
        }
        run = self._get_run(run_input, resume=resume)
        checkpoint = int(run.result_data.get("resume_after_data_row", 0))
        report = _empty_report(run_input, dry_run)

        try:
            batch: list[BceCsvEntry] = []
            selected = 0
            seen_enterprise_numbers: set[str] = set()
            for entry in source.iter_entries():
                report["rows_read"] = source.rows_read
                report["duplicate_units"] += entry.duplicate_units
                if entry.disposition == "rejected":
                    report["rejected"] += 1
                    if entry.reason == "invalid_enterprise_number":
                        report["invalid_enterprise_numbers"] += 1
                    continue
                if entry.disposition == "person_excluded":
                    report["persons_excluded"] += 1
                    continue
                if entry.disposition == "unknown_entity_type_excluded":
                    report["unknown_entity_type_excluded"] += 1
                    continue
                if entry.disposition == "inactive_excluded":
                    report["inactive_excluded"] += 1
                    continue

                candidate = entry.candidate
                if candidate is None:
                    report["rejected"] += 1
                    continue
                report["candidates_read"] += 1
                if not _matches_regions(candidate, TARGET_REGIONS):
                    report["filtered_out"] += 1
                    continue
                selected += 1
                existing = CompanyService.find_existing_company(
                    candidate.enterprise_number
                )
                duplicate_identity = (
                    candidate.enterprise_number in seen_enterprise_numbers
                    or existing is not None
                )
                if duplicate_identity:
                    report["duplicates"] += 1
                seen_enterprise_numbers.add(candidate.enterprise_number)
                if dry_run:
                    if existing is None:
                        report["would_create"] += 1
                    elif _company_differs(existing, candidate):
                        report["would_update"] += 1
                    else:
                        report["unchanged"] += 1
                if entry.last_data_row <= checkpoint:
                    if not dry_run:
                        report["unchanged"] += 1
                    if selected >= limit:
                        break
                    continue
                batch.append(entry)
                if len(batch) >= batch_size:
                    checkpoint = self._persist_batch(
                        batch=batch,
                        run=run,
                        report=report,
                        source=source,
                        retention_policy=retention_policy,
                        dry_run=dry_run,
                    )
                    batch = []
                if selected >= limit:
                    break

            if batch:
                checkpoint = self._persist_batch(
                    batch=batch,
                    run=run,
                    report=report,
                    source=source,
                    retention_policy=retention_policy,
                    dry_run=dry_run,
                )
            report["resume_after_data_row"] = max(checkpoint, source.rows_read)
            source_after = _build_source(
                source.file.path,
                source_format=source_format,
                source_file_id=source.file.source_file_id,
                source_date=source.file.source_date,
                encoding=encoding,
                enterprise_numbers=enterprise_numbers,
                postal_code_regions=postal_code_regions,
            )
            if source_after.file.sha256 != source.file.sha256:
                raise BceCsvError("CSV file changed while it was being imported.")
        except Exception as exc:
            run.status = AgentRun.Status.FAILED
            run.error_message = f"{type(exc).__name__}: {exc}"
            run.finished_at = timezone.now()
            run.result_data = report | {
                "resume_after_data_row": checkpoint,
            }
            run.save(
                update_fields=[
                    "status",
                    "error_message",
                    "finished_at",
                    "result_data",
                ]
            )
            raise

        run.status = AgentRun.Status.COMPLETED
        run.error_message = ""
        run.finished_at = timezone.now()
        run.result_data = report
        run.save(
            update_fields=["status", "error_message", "finished_at", "result_data"]
        )
        return run, report

    @staticmethod
    def _get_run(run_input: dict[str, Any], *, resume: bool) -> AgentRun:
        if not resume:
            return AgentRun.objects.create(
                workflow_type=WORKFLOW_TYPE,
                status=AgentRun.Status.RUNNING,
                started_at=timezone.now(),
                input_data=run_input,
            )
        for previous in AgentRun.objects.filter(
            workflow_type=WORKFLOW_TYPE,
            status__in=[AgentRun.Status.RUNNING, AgentRun.Status.FAILED],
        ):
            if previous.input_data == run_input:
                previous.status = AgentRun.Status.RUNNING
                previous.started_at = timezone.now()
                previous.finished_at = None
                previous.error_message = ""
                previous.save(
                    update_fields=[
                        "status",
                        "started_at",
                        "finished_at",
                        "error_message",
                    ]
                )
                return previous
        raise BceCsvError(
            "No interrupted import matches this file and its import parameters."
        )

    @staticmethod
    def _persist_batch(
        *,
        batch: list[BceCsvEntry],
        run: AgentRun,
        report: dict[str, Any],
        source: BceCsvCompanySource,
        retention_policy,
        dry_run: bool,
    ) -> int:
        batch_checkpoint = max(entry.last_data_row for entry in batch)
        if dry_run:
            report["resume_after_data_row"] = batch_checkpoint
            run.result_data = report.copy()
            run.save(update_fields=["result_data"])
            return batch_checkpoint

        with transaction.atomic():
            data_source = _get_data_source(source)
            for entry in batch:
                candidate = entry.candidate
                if candidate is None:
                    continue
                company, created, changed, company_before = _upsert_company(candidate)
                report["created"] += int(created)
                report["updated"] += int(not created and changed)
                report["unchanged"] += int(not created and not changed)
                units = _upsert_units(company, candidate)
                report["units_created"] += units[0]
                report["units_updated"] += units[1]
                report["units_unchanged"] += units[2]
                if _upsert_source_record(
                    source=source,
                    data_source=data_source,
                    candidate=candidate,
                    company=company,
                    entry=entry,
                    company_created=created,
                    company_before=company_before,
                    unit_provenance=units[3],
                    retention_expires_at=retention_expiry(
                        retention_policy,
                        BCE_SOURCE_RECORD_CATEGORIES,
                        start=source.file.retrieved_at,
                    ),
                ):
                    report["duplicate_source_records"] += 1

            run.result_data = report | {
                "resume_after_data_row": batch_checkpoint,
            }
            run.save(update_fields=["result_data"])
        return batch_checkpoint


def _empty_report(run_input: dict[str, Any], dry_run: bool) -> dict[str, Any]:
    return {
        "source_file_id": run_input["source_file_id"],
        "source_date": run_input["source_date"],
        "sha256": run_input["source_file_sha256"],
        "format": run_input["format"],
        "dry_run": dry_run,
        "rows_read": 0,
        "candidates_read": 0,
        "filtered_out": 0,
        "created": 0,
        "updated": 0,
        "unchanged": 0,
        "would_create": 0,
        "would_update": 0,
        "units_created": 0,
        "units_updated": 0,
        "units_unchanged": 0,
        "rejected": 0,
        "invalid_enterprise_numbers": 0,
        "persons_excluded": 0,
        "unknown_entity_type_excluded": 0,
        "inactive_excluded": 0,
        "duplicate_units": 0,
        "duplicates": 0,
        "duplicate_source_records": 0,
        "resume_after_data_row": 0,
    }


def _build_source(
    path: str | Path,
    *,
    source_format: str,
    source_file_id: str | None,
    source_date: date | None,
    encoding: str,
    enterprise_numbers: list[str] | None,
    postal_code_regions: dict[str, DiscoveryRegion] | None,
):
    if source_format == BCE_CSV_FORMAT:
        if enterprise_numbers:
            raise BceCsvError(
                "Enterprise number filters are only supported for official BCE "
                "Open Data."
            )
        return BceCsvCompanySource(
            path,
            source_file_id=source_file_id,
            source_date=source_date,
            encoding=encoding,
        )
    if source_format == BCE_OPEN_DATA_FORMAT:
        return BceOpenDataCompanySource(
            path,
            enterprise_numbers=enterprise_numbers or [],
            source_file_id=source_file_id,
            source_date=source_date,
            postal_code_regions=postal_code_regions,
        )
    raise BceCsvError(f"Unsupported BCE source format: {source_format!r}.")


def _region_mapping_hash(
    postal_code_regions: dict[str, DiscoveryRegion] | None,
) -> str:
    if not postal_code_regions:
        return ""
    encoded = json.dumps(
        {
            postal_code: region.value
            for postal_code, region in sorted(postal_code_regions.items())
        },
        sort_keys=True,
    ).encode()
    return hashlib.sha256(encoded).hexdigest()


def _get_data_source(source) -> DataSource:
    file = source.file
    name = f"BCE CSV {file.source_file_id[:80]} {file.sha256[:12]}"
    license_info = (
        "Synthetic local fixture; no real-source authorization."
        if source.format == BCE_CSV_FORMAT
        else (
            "Official BCE Open Data snapshot; legal-person records only, "
            "source date and snapshot hash retained. Use remains subject to "
            "the accepted BCE Open Data licence."
        )
    )
    data_source, _ = DataSource.objects.get_or_create(
        name=name,
        source_type="bce_csv",
        defaults={"license_info": license_info},
    )
    return data_source


def _upsert_company(
    candidate: CandidateCompany,
) -> tuple[Company, bool, bool, dict[str, Any] | None]:
    attributes: dict[str, Any] = {}
    if candidate.address:
        attributes["address"] = candidate.address
    if candidate.postal_code:
        attributes["postal_code"] = candidate.postal_code
    if candidate.region != DiscoveryRegion.UNKNOWN:
        attributes["region"] = candidate.region.value
    if candidate.active is not None:
        attributes["is_active"] = candidate.active
    if candidate.nace_codes:
        attributes["nace_codes"] = candidate.nace_codes
    if candidate.domain:
        attributes["domain"] = candidate.domain
    if candidate.website is not None:
        attributes["website"] = str(candidate.website)

    existing = CompanyService.find_existing_company(candidate.enterprise_number)
    previous_values = _company_snapshot(existing) if existing is not None else None
    if existing is not None and not _company_differs(existing, candidate):
        return existing, False, False, previous_values
    company, created = CompanyService.create_or_update_company_with_status(
        name=candidate.name,
        enterprise_number=candidate.enterprise_number,
        **attributes,
    )
    return company, created, not created, previous_values


def _company_snapshot(company: Company) -> dict[str, Any]:
    fields = (
        "name",
        "enterprise_number",
        "domain",
        "website",
        "address",
        "postal_code",
        "region",
        "is_active",
        "nace_codes",
    )
    return {field: getattr(company, field) for field in fields}


def _company_differs(company: Company, candidate: CandidateCompany) -> bool:
    comparable: dict[str, Any] = {"name": candidate.name}
    if candidate.address:
        comparable["address"] = candidate.address
    if candidate.postal_code:
        comparable["postal_code"] = candidate.postal_code
    if candidate.region != DiscoveryRegion.UNKNOWN:
        comparable["region"] = candidate.region.value
    if candidate.active is not None:
        comparable["is_active"] = candidate.active
    if candidate.nace_codes:
        comparable["nace_codes"] = candidate.nace_codes
    if candidate.domain:
        comparable["domain"] = candidate.domain
    if candidate.website is not None:
        comparable["website"] = str(candidate.website)
    return any(
        getattr(company, field_name) != value
        for field_name, value in comparable.items()
    )


def _upsert_units(
    company: Company,
    candidate: CandidateCompany,
) -> tuple[int, int, int, list[dict[str, Any]]]:
    created = 0
    updated = 0
    unchanged = 0
    provenance = []
    for candidate_unit in candidate.establishment_units:
        if candidate_unit.region not in TARGET_REGIONS:
            continue
        previous = EstablishmentUnit.objects.filter(
            establishment_number=candidate_unit.establishment_number
        ).first()
        previous_values = _unit_snapshot(previous) if previous is not None else None
        unit, unit_created = upsert_establishment_unit(company, candidate_unit)
        if unit_created:
            created += 1
        elif previous is not None and _unit_differs(previous, candidate_unit, company):
            updated += 1
        else:
            unchanged += 1
        provenance.append(
            {
                "establishment_number": unit.establishment_number,
                "created": unit_created,
                "before": previous_values,
                "after": _unit_snapshot(unit),
            }
        )
    return created, updated, unchanged, provenance


def _unit_snapshot(unit: EstablishmentUnit) -> dict[str, Any]:
    fields = (
        "company_id",
        "address",
        "postal_code",
        "region",
        "is_active",
        "nace_codes",
    )
    snapshot = {field: getattr(unit, field) for field in fields}
    if snapshot["company_id"] is not None:
        snapshot["company_id"] = str(snapshot["company_id"])
    return snapshot


def _unit_differs(
    unit: EstablishmentUnit,
    candidate_unit: CandidateEstablishmentUnit,
    company: Company,
) -> bool:
    values = {
        "company_id": company.pk,
        "address": candidate_unit.address,
        "postal_code": candidate_unit.postal_code,
        "region": candidate_unit.region.value,
        "is_active": candidate_unit.active,
        "nace_codes": candidate_unit.nace_codes,
    }
    return any(getattr(unit, field) != value for field, value in values.items())


def _upsert_source_record(
    *,
    source,
    data_source: DataSource,
    candidate: CandidateCompany,
    company: Company,
    entry: BceCsvEntry,
    company_created: bool,
    company_before: dict[str, Any] | None,
    unit_provenance: list[dict[str, Any]],
    retention_expires_at,
) -> bool:
    file = source.file
    metadata = {
        "format": source.format,
        "source_file_id": file.source_file_id,
        "source_date": file.source_date.isoformat(),
        "source_file_sha256": file.sha256,
        "first_data_row": entry.first_data_row,
        "last_data_row": entry.last_data_row,
        "entity_type": entry.entity_type,
        "enterprise_active": candidate.active,
        "enterprise_address": candidate.address,
        "enterprise_postal_code": candidate.postal_code,
        "enterprise_region": candidate.region.value,
        "enterprise_nace_codes": candidate.nace_codes,
        "enterprise_domain": candidate.domain,
        "enterprise_website": str(candidate.website or ""),
        "establishment_numbers": [
            unit.establishment_number for unit in candidate.establishment_units
        ],
        "retention_provenance": {
            "company_created": company_created,
            "company_before": company_before,
            "company_after": _company_snapshot(company),
            "units": unit_provenance,
        },
    }
    external_id = hashlib.sha256(
        (
            f"{file.source_file_id}\0{file.sha256}\0"
            f"{candidate.enterprise_number}\0{entry.first_data_row}"
        ).encode()
    ).hexdigest()
    existing = SourceRecord.objects.filter(
        source=data_source,
        external_id=external_id,
    ).first()
    if existing is not None:
        previous_provenance = existing.metadata.get("retention_provenance")
        if isinstance(previous_provenance, dict):
            metadata["retention_provenance"] = previous_provenance
    content_hash = hashlib.sha256(
        json.dumps(metadata, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()
    SourceRecord.objects.update_or_create(
        source=data_source,
        external_id=external_id,
        defaults={
            "company": company,
            "url": str(candidate.provenance.url),
            "title": candidate.provenance.title,
            "content_hash": content_hash,
            "retrieved_at": file.retrieved_at,
            "retention_expires_at": retention_expires_at,
            "metadata": metadata,
        },
    )
    return existing is not None
