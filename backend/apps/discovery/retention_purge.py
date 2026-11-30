import logging
from collections import defaultdict
from datetime import timedelta

from django.db import connection, transaction
from django.db.models import Q
from django.utils import timezone

from apps.audit.models import AgentRun
from apps.companies.models import Company
from apps.discovery.models import (
    BraveRequestAttempt,
    DiscoveryCandidate,
    DiscoveryPilotUsage,
    EstablishmentUnit,
    RetentionPurgeRun,
    SourceRecord,
)
from apps.discovery.retention import (
    RETENTION_FIELDS,
    SOURCE_RECORD_CATEGORIES,
    SOURCE_RECORD_EXPIRY_CATEGORIES,
    get_approved_policy,
    source_type_for_key,
)
from apps.signals.models import CompanySignal

logger = logging.getLogger(__name__)
PURGE_ADVISORY_LOCK_KEY = 5208209153570572871
DEFAULT_BATCH_SIZE = 100


class RetentionPurgeError(RuntimeError):
    pass


class RetentionPurgeBlocked(RetentionPurgeError):
    pass


def run_retention_purge(*, dry_run: bool = True, batch_size: int = DEFAULT_BATCH_SIZE):
    if connection.vendor != "postgresql":
        raise RetentionPurgeError("Retention purge requires PostgreSQL advisory locks.")
    if batch_size < 1:
        raise ValueError("batch_size must be positive.")

    run = RetentionPurgeRun.objects.create(
        status=RetentionPurgeRun.Status.RUNNING,
        dry_run=dry_run,
        counts={},
    )
    locked = False
    counts = _empty_counts()
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_try_advisory_lock(%s)", [PURGE_ADVISORY_LOCK_KEY])
            locked = bool(cursor.fetchone()[0])
        if not locked:
            run.status = RetentionPurgeRun.Status.SKIPPED
            run.failure_message = "Another retention purge is already running."
            run.finished_at = timezone.now()
            run.save(update_fields=["status", "failure_message", "finished_at"])
            return run

        now = timezone.now()
        _mark_abandoned_runs(run, now)
        if dry_run:
            counts = _preview_counts(now)
        else:
            counts = _purge_expired_candidates(run, counts, batch_size, now)
            counts = _purge_expired_signals(run, counts, batch_size, now)
            counts = _purge_expired_technical_metadata(run, counts, batch_size, now)
            counts = _purge_expired_technical_logs(run, counts, batch_size, now)
            counts = _purge_expired_source_records(run, counts, batch_size, now)
            counts = _purge_expired_brave_audit(run, counts, batch_size, now)

        run.status = RetentionPurgeRun.Status.SUCCEEDED
        run.counts = counts
        run.finished_at = timezone.now()
        run.save(update_fields=["status", "counts", "finished_at"])
        logger.info(
            "Retention purge completed run=%s dry_run=%s counts=%s",
            run.pk,
            dry_run,
            counts,
        )
        return run
    except Exception as exc:
        run.status = RetentionPurgeRun.Status.FAILED
        run.counts = counts
        run.failure_message = f"{type(exc).__name__}: {exc}"[:500]
        run.finished_at = timezone.now()
        run.save(update_fields=["status", "counts", "failure_message", "finished_at"])
        logger.exception("Retention purge failed run=%s", run.pk)
        raise
    finally:
        if locked:
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT pg_advisory_unlock(%s)",
                    [PURGE_ADVISORY_LOCK_KEY],
                )


def _mark_abandoned_runs(current_run, now):
    abandoned = RetentionPurgeRun.objects.filter(
        status=RetentionPurgeRun.Status.RUNNING
    ).exclude(pk=current_run.pk)
    count = abandoned.update(
        status=RetentionPurgeRun.Status.FAILED,
        finished_at=now,
        failure_message="Previous purge ended before recording completion.",
    )
    if count:
        logger.warning("Marked %s abandoned retention purge run(s) failed.", count)


def _empty_counts() -> dict[str, int]:
    return {
        "candidates": 0,
        "source_records": 0,
        "signals": 0,
        "technical_metadata_records": 0,
        "technical_logs": 0,
        "companies": 0,
        "establishment_units": 0,
        "brave_request_attempts": 0,
        "pilot_usage_rows": 0,
    }


def _preview_counts(now) -> dict[str, int]:
    counts = _empty_counts()
    candidates = DiscoveryCandidate.objects.filter(retention_expires_at__lte=now)
    counts["candidates"] = candidates.count()
    source_query = _expired_source_records_query(now)
    expired_records = SourceRecord.objects.filter(source_query)
    counts["source_records"] = expired_records.count()
    counts["signals"] = CompanySignal.objects.filter(
        Q(retention_expires_at__lte=now) | Q(source_record__in=expired_records)
    ).count()
    website_cutoff = _source_category_cutoff("website", "technical_metadata", now)
    if website_cutoff is not None:
        counts["technical_metadata_records"] = (
            SourceRecord.objects.filter(
                source__source_type="website",
                retrieved_at__lte=website_cutoff,
            )
            .filter(
                Q(metadata__has_key="page_type") | Q(metadata__has_key="redirect_count")
            )
            .count()
        )
    counts["technical_logs"] = _expired_technical_logs_query(now).count()
    counts["companies"] = (
        expired_records.filter(source__source_type="bce_csv")
        .exclude(company_id__isnull=True)
        .values("company_id")
        .distinct()
        .count()
    )
    counts["establishment_units"] = _count_expired_bce_units(expired_records)
    audit_cutoff = _brave_audit_cutoff(now)
    if audit_cutoff is not None:
        usage = DiscoveryPilotUsage.objects.filter(
            agent_run__workflow_type="discovery_orchestration",
            agent_run__status__in=[
                AgentRun.Status.COMPLETED,
                AgentRun.Status.FAILED,
            ],
            updated_at__lte=audit_cutoff,
        )
        counts["pilot_usage_rows"] = usage.count()
        counts["brave_request_attempts"] = BraveRequestAttempt.objects.filter(
            usage__in=usage
        ).count()
    return counts


def _expired_source_records_query(now):
    query = Q(pk__in=[])
    for source_key, categories in SOURCE_RECORD_CATEGORIES.items():
        source_type = source_type_for_key(source_key)
        query |= Q(
            source__source_type=source_type,
            retention_expires_at__lte=now,
        )
        try:
            policy = get_approved_policy(source_key, categories)
        except PermissionError:
            continue
        expiry_categories = SOURCE_RECORD_EXPIRY_CATEGORIES[source_key]
        expiry_days = min(
            getattr(policy, RETENTION_FIELDS[category])
            for category in expiry_categories
        )
        cutoff = now - timedelta(days=expiry_days)
        query |= Q(
            retention_expires_at__isnull=True,
            source__source_type=source_type,
            retrieved_at__lte=cutoff,
        )
    return query


def _source_category_cutoff(source_key, category, now):
    try:
        policy = get_approved_policy(source_key, (category,))
    except PermissionError:
        return None
    return now - timedelta(days=getattr(policy, RETENTION_FIELDS[category]))


def _expired_technical_logs_query(now):
    query = Q(pk__in=[])
    for source_key, workflow_types in (
        ("bce-csv", ("bce_csv_import",)),
        (
            "website",
            (
                "bce_website_pilot",
                "discovery_orchestration",
                "prospect_discovery",
                "website_enrichment",
            ),
        ),
    ):
        cutoff = _source_category_cutoff(source_key, "technical_metadata", now)
        if cutoff is not None:
            query |= Q(
                workflow_type__in=workflow_types,
                status__in=[AgentRun.Status.COMPLETED, AgentRun.Status.FAILED],
                finished_at__lte=cutoff,
            )
    return AgentRun.objects.filter(query).exclude(
        input_data={},
        result_data={},
        error_message="",
    )


def _purge_expired_signals(run, counts, batch_size, now):
    while True:
        ids = list(
            CompanySignal.objects.filter(retention_expires_at__lte=now)
            .order_by("retention_expires_at", "pk")
            .values_list("pk", flat=True)[:batch_size]
        )
        if not ids:
            return counts
        with transaction.atomic():
            CompanySignal.objects.filter(pk__in=ids).delete()
            batch_counts = {**counts, "signals": counts["signals"] + len(ids)}
            _save_progress(run, batch_counts)
        counts = batch_counts


def _purge_expired_technical_metadata(run, counts, batch_size, now):
    cutoff = _source_category_cutoff("website", "technical_metadata", now)
    if cutoff is None:
        return counts
    while True:
        records = list(
            SourceRecord.objects.filter(
                source__source_type="website",
                retrieved_at__lte=cutoff,
            )
            .filter(
                Q(metadata__has_key="page_type") | Q(metadata__has_key="redirect_count")
            )
            .order_by("retrieved_at", "pk")[:batch_size]
        )
        if not records:
            return counts
        with transaction.atomic():
            for record in records:
                metadata = dict(record.metadata)
                for key in ("page_type", "redirect_count"):
                    metadata.pop(key, None)
                record.metadata = metadata
                record.save(update_fields=["metadata"])
            batch_counts = {
                **counts,
                "technical_metadata_records": (
                    counts["technical_metadata_records"] + len(records)
                ),
            }
            _save_progress(run, batch_counts)
        counts = batch_counts


def _purge_expired_technical_logs(run, counts, batch_size, now):
    while True:
        ids = list(
            _expired_technical_logs_query(now)
            .order_by("finished_at", "pk")
            .values_list("pk", flat=True)[:batch_size]
        )
        if not ids:
            return counts
        with transaction.atomic():
            AgentRun.objects.filter(pk__in=ids).update(
                input_data={},
                result_data={},
                error_message="",
            )
            batch_counts = {
                **counts,
                "technical_logs": counts["technical_logs"] + len(ids),
            }
            _save_progress(run, batch_counts)
        counts = batch_counts


def _purge_expired_candidates(run, counts, batch_size, now):
    while True:
        ids = list(
            DiscoveryCandidate.objects.filter(retention_expires_at__lte=now)
            .order_by("retention_expires_at", "pk")
            .values_list("pk", flat=True)[:batch_size]
        )
        if not ids:
            return counts
        with transaction.atomic():
            DiscoveryCandidate.objects.filter(pk__in=ids).delete()
            batch_counts = {**counts, "candidates": counts["candidates"] + len(ids)}
            _save_progress(run, batch_counts)
        counts = batch_counts


def _purge_expired_source_records(run, counts, batch_size, now):
    for source_key, _categories in SOURCE_RECORD_CATEGORIES.items():
        source_type = source_type_for_key(source_key)
        while True:
            query = _expired_source_records_query(now) & Q(
                source__source_type=source_type
            )
            ids = list(
                SourceRecord.objects.filter(query)
                .order_by("company_id", "pk")
                .values_list("pk", flat=True)[:batch_size]
            )
            if not ids:
                break
            if source_key == "bce-csv":
                company_ids = list(
                    SourceRecord.objects.filter(pk__in=ids)
                    .exclude(company_id__isnull=True)
                    .values_list("company_id", flat=True)
                    .distinct()
                )
                if company_ids:
                    ids.extend(
                        SourceRecord.objects.filter(query, company_id__in=company_ids)
                        .exclude(pk__in=ids)
                        .values_list("pk", flat=True)
                    )
            with transaction.atomic():
                records = list(
                    SourceRecord.objects.select_related("company", "source")
                    .filter(pk__in=ids)
                    .order_by("company_id", "retrieved_at", "pk")
                )
                signal_count = CompanySignal.objects.filter(
                    source_record_id__in=ids
                ).count()
                batch_counts = dict(counts)
                if source_key == "bce-csv":
                    company_counts = _purge_bce_company_data(records, now)
                    for key, value in company_counts.items():
                        batch_counts[key] += value
                CompanySignal.objects.filter(source_record_id__in=ids).delete()
                SourceRecord.objects.filter(pk__in=ids).delete()
                batch_counts["signals"] += signal_count
                batch_counts["source_records"] += len(ids)
                _save_progress(run, batch_counts)
            counts = batch_counts
    return counts


def _purge_bce_company_data(records, now):
    counts = {"companies": 0, "establishment_units": 0}
    by_company = defaultdict(list)
    for record in records:
        if record.company_id:
            by_company[record.company_id].append(record)
    for company_id, expired_records in by_company.items():
        company = Company.objects.select_for_update().get(pk=company_id)
        expired_ids = [record.pk for record in expired_records]
        if (
            SourceRecord.objects.filter(
                company_id=company_id,
                source__source_type="bce_csv",
            )
            .exclude(pk__in=expired_ids)
            .exists()
        ):
            raise RetentionPurgeBlocked(
                f"BCE data for company {company_id} also has non-expired provenance."
            )
        provenance = []
        for record in expired_records:
            item = record.metadata.get("retention_provenance")
            if not isinstance(item, dict):
                raise RetentionPurgeBlocked(
                    "Legacy BCE record lacks reversible field provenance."
                )
            provenance.append((record.retrieved_at, item))
        provenance.sort(key=lambda item: item[0])
        latest_company = provenance[-1][1].get("company_after")
        if not isinstance(latest_company, dict):
            raise RetentionPurgeBlocked("BCE company field snapshots are incomplete.")
        current_company = _company_values(company, latest_company)
        if current_company != latest_company:
            raise RetentionPurgeBlocked(
                "BCE company data changed after import; manual review is required."
            )
        if any(item.get("company_created") is True for _, item in provenance):
            has_other_data = (
                SourceRecord.objects.filter(company_id=company_id)
                .exclude(pk__in=expired_ids)
                .exists()
                or DiscoveryCandidate.objects.filter(
                    matched_company=company,
                    review_status=DiscoveryCandidate.ReviewStatus.ACCEPTED,
                ).exists()
                or company.qualifications.exists()
                or CompanySignal.objects.filter(company=company)
                .exclude(source_record_id__in=expired_ids)
                .exists()
            )
            if has_other_data:
                raise RetentionPurgeBlocked(
                    f"BCE-created company {company_id} has unrelated data."
                )
            unit_numbers = {
                unit["establishment_number"]
                for _, item in provenance
                for unit in item.get("units", [])
                if isinstance(unit, dict) and unit.get("establishment_number")
            }
            if company.establishment_units.exclude(
                establishment_number__in=unit_numbers
            ).exists():
                raise RetentionPurgeBlocked(
                    f"BCE-created company {company_id} has untracked units."
                )
            counts["establishment_units"] += _restore_bce_units(provenance, company)
            company.delete()
            counts["companies"] += 1
            continue
        previous_company = provenance[0][1].get("company_before")
        if not isinstance(previous_company, dict):
            raise RetentionPurgeBlocked("BCE company prior values are missing.")
        for field, value in previous_company.items():
            setattr(company, field, value)
        company.save(update_fields=list(previous_company) + ["updated_at"])
        counts["establishment_units"] += _restore_bce_units(provenance, company)
    return counts


def _company_values(company, fields):
    return {field: getattr(company, field) for field in fields}


def _restore_bce_units(provenance, company):
    unit_history = defaultdict(list)
    for retrieved_at, item in provenance:
        units = item.get("units")
        if not isinstance(units, list):
            raise RetentionPurgeBlocked("BCE establishment-unit snapshots are missing.")
        for unit in units:
            if not isinstance(unit, dict) or not unit.get("establishment_number"):
                raise RetentionPurgeBlocked("BCE unit snapshot is malformed.")
            unit_history[unit["establishment_number"]].append((retrieved_at, unit))

    changed = 0
    for number, history in unit_history.items():
        history.sort(key=lambda item: item[0])
        first = history[0][1]
        latest = history[-1][1]
        unit = (
            EstablishmentUnit.objects.select_for_update()
            .filter(establishment_number=number)
            .first()
        )
        if unit is None:
            continue
        latest_values = latest.get("after")
        if not isinstance(latest_values, dict) or not _snapshot_matches(
            unit, latest_values
        ):
            raise RetentionPurgeBlocked(
                "BCE establishment-unit data changed after import; manual review "
                "is required."
            )
        if any(item.get("created") is True for _, item in history):
            unit.delete()
        else:
            previous_values = first.get("before")
            if not isinstance(previous_values, dict):
                raise RetentionPurgeBlocked("BCE unit prior values are missing.")
            for field, value in previous_values.items():
                setattr(unit, field, value)
            unit.save(
                update_fields=[
                    "company" if field == "company_id" else field
                    for field in previous_values
                ]
            )
        changed += 1
    return changed


def _snapshot_matches(instance, expected_values):
    for field, expected in expected_values.items():
        actual = getattr(instance, field)
        if field.endswith("_id") and actual is not None:
            if str(actual) != str(expected):
                return False
        elif actual != expected:
            return False
    return True


def _count_expired_bce_units(expired_records):
    numbers = set()
    for metadata in (
        expired_records.filter(source__source_type="bce_csv")
        .values_list("metadata", flat=True)
        .iterator()
    ):
        provenance = metadata.get("retention_provenance")
        if not isinstance(provenance, dict):
            continue
        units = provenance.get("units")
        if isinstance(units, list):
            numbers.update(
                item["establishment_number"]
                for item in units
                if isinstance(item, dict) and item.get("establishment_number")
            )
    return len(numbers)


def _purge_expired_brave_audit(run, counts, batch_size, now):
    cutoff = _brave_audit_cutoff(now)
    if cutoff is None:
        return counts
    while True:
        ids = list(
            DiscoveryPilotUsage.objects.filter(
                agent_run__workflow_type="discovery_orchestration",
                agent_run__status__in=[
                    AgentRun.Status.COMPLETED,
                    AgentRun.Status.FAILED,
                ],
                updated_at__lte=cutoff,
            )
            .order_by("updated_at", "pk")
            .values_list("pk", flat=True)[:batch_size]
        )
        if not ids:
            return counts
        with transaction.atomic():
            attempts = BraveRequestAttempt.objects.filter(usage_id__in=ids).count()
            DiscoveryPilotUsage.objects.filter(pk__in=ids).delete()
            batch_counts = {
                **counts,
                "brave_request_attempts": counts["brave_request_attempts"] + attempts,
                "pilot_usage_rows": counts["pilot_usage_rows"] + len(ids),
            }
            _save_progress(run, batch_counts)
        counts = batch_counts


def _brave_audit_cutoff(now):
    try:
        policy = get_approved_policy("brave", ("audit_metadata",))
    except PermissionError:
        return None
    return now - timedelta(days=policy.audit_metadata_retention_days)


def _save_progress(run, counts):
    run.counts = dict(counts)
    run.save(update_fields=["counts"])
