from datetime import date
from pathlib import Path

from django.core.exceptions import ValidationError as DjangoValidationError
from django.core.management.base import BaseCommand, CommandError

from apps.discovery.bce_csv import BceCsvError
from apps.discovery.bce_csv_import import BceCsvImportService


class Command(BaseCommand):
    help = "Import a synthetic-format local BCE CSV file or directory."

    def add_arguments(self, parser) -> None:
        parser.add_argument("path", help="CSV file or directory containing CSV files.")
        parser.add_argument("--source-id")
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
                run, report = BceCsvImportService().run(
                    csv_path,
                    source_file_id=source_file_id,
                    source_date=source_date,
                    encoding=options["encoding"],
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
            f"unknown entity types excluded: {report['unknown_entity_type_excluded']}"
        )
        self.stdout.write(
            f"Duplicate BCE identities: {report['duplicates']}; "
            f"duplicate units in file: {report['duplicate_units']}; "
            f"duplicate provenance records: {report['duplicate_source_records']}"
        )
