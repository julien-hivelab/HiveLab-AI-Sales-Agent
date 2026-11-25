import json
from datetime import date
from pathlib import Path

from django.core.exceptions import ValidationError as DjangoValidationError
from django.core.management.base import BaseCommand, CommandError

from apps.discovery.bce_csv import (
    BCE_CSV_FORMAT,
    BCE_OPEN_DATA_FORMAT,
    BceCsvError,
)
from apps.discovery.bce_csv_import import BceCsvImportService
from apps.discovery.schemas import DiscoveryRegion


class Command(BaseCommand):
    help = "Import a synthetic BCE CSV fixture or selected official Open Data records."

    def add_arguments(self, parser) -> None:
        parser.add_argument(
            "path",
            help="CSV fixture, directory, or official BCE Open Data ZIP archive.",
        )
        parser.add_argument(
            "--format",
            choices=[BCE_CSV_FORMAT, BCE_OPEN_DATA_FORMAT],
            default=BCE_CSV_FORMAT,
            dest="source_format",
        )
        parser.add_argument("--source-id")
        parser.add_argument(
            "--enterprise-number",
            action="append",
            help="Official BCE enterprise number to import (repeat up to 10 times).",
        )
        parser.add_argument(
            "--region-map",
            help="Optional JSON postal-code to official region mapping.",
        )
        parser.add_argument(
            "--source-date",
            help="Source date in ISO format (YYYY-MM-DD); defaults to file mtime.",
        )
        parser.add_argument(
            "--encoding",
            choices=["utf-8-sig", "utf-8", "cp1252"],
            default="utf-8-sig",
        )
        parser.add_argument("--batch-size", type=int, default=100)
        parser.add_argument("--limit", type=int)
        parser.add_argument("--dry-run", action="store_true")
        parser.add_argument(
            "--resume",
            action="store_true",
            help="Resume a failed or interrupted import of the exact same input.",
        )

    def handle(self, *args, **options) -> None:
        path = Path(options["path"])
        if not path.exists():
            raise CommandError(f"Input path does not exist: {path}")
        if path.is_dir():
            files = sorted(
                (
                    child
                    for child in path.iterdir()
                    if child.is_file() and child.suffix.casefold() == ".csv"
                ),
                key=lambda child: child.name.casefold(),
            )
        elif path.is_file():
            files = [path]
        else:
            raise CommandError(f"Input path is not a file or directory: {path}")
        if not files:
            raise CommandError(f"No CSV files found in: {path}")

        try:
            source_date = (
                date.fromisoformat(options["source_date"])
                if options["source_date"]
                else None
            )
        except ValueError as exc:
            raise CommandError("--source-date must use YYYY-MM-DD.") from exc

        for csv_path in files:
            source_file_id = options["source_id"]
            if source_file_id and path.is_dir() and len(files) > 1:
                source_file_id = f"{source_file_id}/{csv_path.name}"
            try:
                region_map = _read_region_map(options["region_map"])
                run, report = BceCsvImportService().run(
                    csv_path,
                    source_file_id=source_file_id,
                    source_date=source_date,
                    encoding=options["encoding"],
                    source_format=options["source_format"],
                    enterprise_numbers=options["enterprise_number"],
                    postal_code_regions=region_map,
                    batch_size=options["batch_size"],
                    limit=options["limit"],
                    dry_run=options["dry_run"],
                    resume=options["resume"],
                )
            except (
                BceCsvError,
                DjangoValidationError,
                OSError,
                ValueError,
            ) as exc:
                raise CommandError(str(exc)) from exc
            self._write_report(run.pk, report)

    def _write_report(self, run_id, report: dict[str, object]) -> None:
        mode = "dry-run" if report["dry_run"] else "persisted"
        self.stdout.write(
            self.style.SUCCESS(f"Import run {run_id}: completed ({mode})")
        )
        self.stdout.write(
            f"Source: {report['source_file_id']} "
            f"({report['source_date']}, SHA-256 {report['sha256']})"
        )
        self.stdout.write(
            f"Rows read: {report['rows_read']}; "
            f"candidates: {report['candidates_read']}; "
            f"filtered out: {report['filtered_out']}"
        )
        self.stdout.write(
            f"Created: {report['created']}; updated: {report['updated']}; "
            f"unchanged: {report['unchanged']}"
        )
        if report["dry_run"]:
            self.stdout.write(
                f"Would create: {report['would_create']}; "
                f"would update: {report['would_update']}"
            )
        self.stdout.write(
            f"Units created: {report['units_created']}; "
            f"updated: {report['units_updated']}; "
            f"unchanged: {report['units_unchanged']}"
        )
        self.stdout.write(
            f"Rejected: {report['rejected']} "
            f"(invalid BCE numbers: {report['invalid_enterprise_numbers']}); "
            f"persons excluded: {report['persons_excluded']}; "
            f"inactive excluded: {report['inactive_excluded']}; "
            f"unknown entity types excluded: {report['unknown_entity_type_excluded']}"
        )
        self.stdout.write(
            f"Duplicate BCE identities: {report['duplicates']}; "
            f"duplicate units in file: {report['duplicate_units']}; "
            f"duplicate provenance records: {report['duplicate_source_records']}"
        )


def _read_region_map(path: str | None) -> dict[str, DiscoveryRegion] | None:
    if path is None:
        return None
    try:
        mapping = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise CommandError(f"Could not read region map: {exc}") from exc
    if not isinstance(mapping, dict):
        raise CommandError("Region map must be a JSON object.")
    result = {}
    for postal_code, region in mapping.items():
        if (
            not isinstance(postal_code, str)
            or not postal_code.isdigit()
            or len(postal_code) != 4
            or not isinstance(region, str)
        ):
            raise CommandError(
                "Region map keys must be four-digit postal codes and values "
                "must be region names."
            )
        try:
            result[postal_code] = DiscoveryRegion(region)
        except ValueError as exc:
            raise CommandError(
                f"Unknown region in map for postal code {postal_code!r}."
            ) from exc
    return result
