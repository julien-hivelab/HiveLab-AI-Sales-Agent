import csv
import hashlib
import re
import unicodedata
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time
from pathlib import Path

from pydantic import ValidationError as PydanticValidationError

from apps.discovery.schemas import (
    CandidateCompany,
    CandidateEstablishmentUnit,
    CandidateQuery,
    DiscoveryRegion,
    ProviderPage,
    SourceProvenance,
)

BCE_CSV_FORMAT = "hivelab-bce-synthetic-v1"
REQUIRED_COLUMNS = {"enterprise_number", "enterprise_name"}
ALLOWED_COLUMNS = {
    "enterprise_number",
    "enterprise_name",
    "entity_type",
    "enterprise_status",
    "enterprise_address",
    "enterprise_postal_code",
    "enterprise_region",
    "enterprise_nace_codes",
    "establishment_number",
    "establishment_status",
    "establishment_address",
    "establishment_postal_code",
    "establishment_region",
    "establishment_nace_codes",
}
ENTITY_TYPES = {"legal_person", "natural_person", "unknown"}
STATUS_VALUES = {"": None, "active": True, "inactive": False, "unknown": None}
REGION_VALUES = {
    "wallonie": DiscoveryRegion.WALLONIA,
    "wallonia": DiscoveryRegion.WALLONIA,
    "bruxelles": DiscoveryRegion.BRUSSELS,
    "brussels": DiscoveryRegion.BRUSSELS,
    "flandre": DiscoveryRegion.FLANDERS,
    "flanders": DiscoveryRegion.FLANDERS,
    "vlaanderen": DiscoveryRegion.FLANDERS,
    "unknown": DiscoveryRegion.UNKNOWN,
    "": DiscoveryRegion.UNKNOWN,
}


class BceCsvError(ValueError):
    pass


class BceCsvFormatError(BceCsvError):
    pass


@dataclass(frozen=True)
class BceCsvEntry:
    candidate: CandidateCompany | None
    first_data_row: int
    last_data_row: int
    disposition: str
    reason: str = ""
    entity_type: str = "unknown"
    duplicate_units: int = 0


@dataclass(frozen=True)
class BceCsvFile:
    path: Path
    source_file_id: str
    source_date: date
    sha256: str

    @classmethod
    def from_path(
        cls,
        path: Path,
        *,
        source_file_id: str | None = None,
        source_date: date | None = None,
    ) -> "BceCsvFile":
        path = path.resolve()
        if not path.is_file():
            raise BceCsvError(f"CSV file not found: {path}")
        digest = hashlib.sha256()
        with path.open("rb") as source_file:
            for chunk in iter(lambda: source_file.read(1024 * 1024), b""):
                digest.update(chunk)
        stat = path.stat()
        file_date = source_date or datetime.fromtimestamp(stat.st_mtime, tz=UTC).date()
        file_id = source_file_id or path.name
        if not file_id.strip() or len(file_id) > 200:
            raise BceCsvError("Source file ID must contain 1 to 200 characters.")
        return cls(
            path=path,
            source_file_id=file_id.strip(),
            source_date=file_date,
            sha256=digest.hexdigest(),
        )

    @property
    def retrieved_at(self) -> datetime:
        return datetime.combine(self.source_date, time.min, tzinfo=UTC)


@dataclass
class _CompanyBuilder:
    source_file: BceCsvFile
    enterprise_number: str
    first_data_row: int
    last_data_row: int
    company_values: dict[str, object] = field(default_factory=dict)
    units: dict[str, CandidateEstablishmentUnit] = field(default_factory=dict)
    duplicate_units: int = 0
    error: str = ""

    def add_row(self, row: dict[str, str], row_number: int) -> None:
        self.last_data_row = row_number
        try:
            values = _company_values(row)
        except BceCsvError as exc:
            self.error = str(exc)
            return
        for field_name, value in values.items():
            current = self.company_values.get(field_name)
            if _is_missing(value):
                continue
            if _is_missing(current):
                self.company_values[field_name] = value
            elif current != value:
                self.error = f"conflicting_{field_name}"

        try:
            unit = _parse_unit(row)
        except BceCsvError as exc:
            self.error = str(exc)
            return
        if unit is None:
            return
        existing = self.units.get(unit.establishment_number)
        if existing is None:
            self.units[unit.establishment_number] = unit
        elif existing == unit:
            self.duplicate_units += 1
        else:
            self.error = "conflicting_establishment_unit"

    def finish(self) -> BceCsvEntry:
        entity_type = str(self.company_values.get("entity_type", "unknown"))
        if self.error:
            return BceCsvEntry(
                candidate=None,
                first_data_row=self.first_data_row,
                last_data_row=self.last_data_row,
                disposition="rejected",
                reason=self.error,
                entity_type=entity_type,
                duplicate_units=self.duplicate_units,
            )
        if entity_type == "natural_person":
            return BceCsvEntry(
                candidate=None,
                first_data_row=self.first_data_row,
                last_data_row=self.last_data_row,
                disposition="person_excluded",
                entity_type=entity_type,
                duplicate_units=self.duplicate_units,
            )
        if entity_type != "legal_person":
            return BceCsvEntry(
                candidate=None,
                first_data_row=self.first_data_row,
                last_data_row=self.last_data_row,
                disposition="unknown_entity_type_excluded",
                entity_type=entity_type,
                duplicate_units=self.duplicate_units,
            )

        try:
            candidate = CandidateCompany(
                external_id=f"{self.source_file.source_file_id}:{self.enterprise_number}",
                name=str(self.company_values["name"]),
                enterprise_number=self.enterprise_number,
                address=str(self.company_values.get("address", "")),
                postal_code=str(self.company_values.get("postal_code", "")),
                region=self.company_values.get("region", DiscoveryRegion.UNKNOWN),
                active=self.company_values.get("active"),
                nace_codes=self.company_values.get("nace_codes", []),
                provenance=SourceProvenance(
                    source_key="bce-csv",
                    external_id=(
                        f"{self.source_file.source_file_id}:{self.enterprise_number}"
                    ),
                    url=f"https://local.invalid/bce/{self.source_file.sha256}",
                    title="Source CSV locale; URL officielle non fournie",
                    retrieved_at=self.source_file.retrieved_at,
                    excerpt="Fichier CSV local; droits de réutilisation à vérifier.",
                ),
                establishment_units=list(self.units.values()),
            )
        except (PydanticValidationError, KeyError) as exc:
            return BceCsvEntry(
                candidate=None,
                first_data_row=self.first_data_row,
                last_data_row=self.last_data_row,
                disposition="rejected",
                reason=f"invalid_candidate: {exc}",
                entity_type=entity_type,
                duplicate_units=self.duplicate_units,
            )
        return BceCsvEntry(
            candidate=candidate,
            first_data_row=self.first_data_row,
            last_data_row=self.last_data_row,
            disposition="candidate",
            entity_type=entity_type,
            duplicate_units=self.duplicate_units,
        )


class BceCsvCompanySource:
    """Streaming adapter for the documented synthetic CSV fixture format."""

    provider_name = "bce_csv"

    def __init__(
        self,
        path: str | Path,
        *,
        source_file_id: str | None = None,
        source_date: date | None = None,
        encoding: str = "utf-8-sig",
    ) -> None:
        if encoding not in {"utf-8-sig", "utf-8", "cp1252"}:
            raise BceCsvError("Encoding must be utf-8-sig, utf-8, or cp1252.")
        self.file = BceCsvFile.from_path(
            Path(path),
            source_file_id=source_file_id,
            source_date=source_date,
        )
        self.encoding = encoding
        self.rows_read = 0
        self._entry_iterator: Iterator[BceCsvEntry] | None = None
        self._returned = 0
        self._finished = False

    def iter_entries(self) -> Iterator[BceCsvEntry]:
        try:
            with self.file.path.open(
                "r",
                encoding=self.encoding,
                errors="strict",
                newline="",
            ) as csv_file:
                reader = csv.reader(csv_file, strict=True)
                try:
                    raw_header = next(reader)
                except StopIteration as exc:
                    raise BceCsvFormatError("CSV file is empty.") from exc
                headers = _validate_header(raw_header)
                builder: _CompanyBuilder | None = None
                for row_number, values in enumerate(reader, start=1):
                    self.rows_read = row_number
                    if len(values) != len(headers):
                        if builder is not None:
                            yield builder.finish()
                            builder = None
                        yield BceCsvEntry(
                            candidate=None,
                            first_data_row=row_number,
                            last_data_row=row_number,
                            disposition="rejected",
                            reason="malformed_row",
                        )
                        continue

                    row = {
                        header: _clean(values[index])
                        for index, header in enumerate(headers)
                    }
                    try:
                        enterprise_number = _normalize_bce(
                            row.get("enterprise_number", "")
                        )
                    except BceCsvError as exc:
                        if builder is not None:
                            yield builder.finish()
                            builder = None
                        yield BceCsvEntry(
                            candidate=None,
                            first_data_row=row_number,
                            last_data_row=row_number,
                            disposition="rejected",
                            reason=str(exc),
                        )
                        continue

                    if (
                        builder is not None
                        and enterprise_number != builder.enterprise_number
                    ):
                        yield builder.finish()
                        builder = None
                    if builder is None:
                        builder = _CompanyBuilder(
                            source_file=self.file,
                            enterprise_number=enterprise_number,
                            first_data_row=row_number,
                            last_data_row=row_number,
                        )
                    builder.add_row(row, row_number)
                if builder is not None:
                    yield builder.finish()
        except UnicodeDecodeError as exc:
            raise BceCsvFormatError(
                f"Could not decode CSV as {self.encoding}; choose a supported encoding."
            ) from exc
        except csv.Error as exc:
            raise BceCsvFormatError(
                f"Malformed CSV near physical line {self.rows_read + 2}: {exc}"
            ) from exc

    def discover(self, query: CandidateQuery) -> ProviderPage[CandidateCompany]:
        if query.limit < 1:
            raise BceCsvError("Page limit must be positive.")
        cursor = _cursor_value(query.cursor)
        if cursor != self._returned:
            raise BceCsvError("CSV source cursors must be consumed sequentially.")
        if self._entry_iterator is None:
            self._entry_iterator = self.iter_entries()

        candidates: list[CandidateCompany] = []
        while len(candidates) < query.limit and not self._finished:
            try:
                entry = next(self._entry_iterator)
            except StopIteration:
                self._finished = True
                break
            if entry.candidate is None or not _matches_regions(
                entry.candidate,
                set(query.regions),
            ):
                continue
            candidates.append(entry.candidate)
        self._returned += len(candidates)
        next_cursor = None if self._finished else str(self._returned)
        return ProviderPage(
            items=candidates,
            next_cursor=next_cursor,
            total_estimate=None,
        )


def _validate_header(raw_header: list[str]) -> list[str]:
    headers = [_clean(value).casefold() for value in raw_header]
    if not headers or any(not value for value in headers):
        raise BceCsvFormatError("CSV headers must be non-empty.")
    if len(set(headers)) != len(headers):
        raise BceCsvFormatError("CSV contains duplicate column names.")
    missing = REQUIRED_COLUMNS - set(headers)
    unknown = set(headers) - ALLOWED_COLUMNS
    if missing:
        raise BceCsvFormatError(
            "CSV is missing required columns: " + ", ".join(sorted(missing))
        )
    if unknown:
        raise BceCsvFormatError(
            "Unsupported CSV columns: " + ", ".join(sorted(unknown))
        )
    return headers


def _company_values(row: dict[str, str]) -> dict[str, object]:
    entity_type = row.get("entity_type", "unknown").casefold() or "unknown"
    if entity_type not in ENTITY_TYPES:
        raise BceCsvError("invalid_entity_type")
    name = _clean(row.get("enterprise_name", ""))
    if not name:
        raise BceCsvError("missing_enterprise_name")
    return {
        "name": name,
        "entity_type": entity_type,
        "active": _parse_status(row.get("enterprise_status", "")),
        "address": _clean(row.get("enterprise_address", "")),
        "postal_code": _clean(row.get("enterprise_postal_code", "")),
        "region": _parse_region(row.get("enterprise_region", "")),
        "nace_codes": _parse_codes(row.get("enterprise_nace_codes", "")),
    }


def _parse_unit(row: dict[str, str]) -> CandidateEstablishmentUnit | None:
    number = row.get("establishment_number", "")
    unit_fields = (
        "establishment_status",
        "establishment_address",
        "establishment_postal_code",
        "establishment_region",
        "establishment_nace_codes",
    )
    if not number:
        if any(row.get(field_name, "") for field_name in unit_fields):
            raise BceCsvError("unit_fields_without_establishment_number")
        return None
    if not re.fullmatch(r"[0-9]{10}", number):
        raise BceCsvError("invalid_establishment_number")
    try:
        return CandidateEstablishmentUnit(
            establishment_number=number,
            address=row.get("establishment_address", ""),
            postal_code=row.get("establishment_postal_code", ""),
            region=_parse_region(row.get("establishment_region", "")),
            active=_parse_status(row.get("establishment_status", "")),
            nace_codes=_parse_codes(row.get("establishment_nace_codes", "")),
        )
    except PydanticValidationError as exc:
        raise BceCsvError(f"invalid_establishment_unit: {exc}") from exc


def _normalize_bce(value: str) -> str:
    from django.core.exceptions import ValidationError

    from apps.companies.enterprise_number import normalize_enterprise_number

    try:
        result = normalize_enterprise_number(value)
    except ValidationError as exc:
        raise BceCsvError("invalid_enterprise_number") from exc
    if result is None:
        raise BceCsvError("invalid_enterprise_number")
    return result


def _parse_status(value: str) -> bool | None:
    normalized = _clean(value).casefold()
    if normalized not in STATUS_VALUES:
        raise BceCsvError("invalid_activity_status")
    return STATUS_VALUES[normalized]


def _parse_region(value: str) -> DiscoveryRegion:
    normalized = _clean(value).casefold()
    if normalized not in REGION_VALUES:
        raise BceCsvError("invalid_region")
    return REGION_VALUES[normalized]


def _parse_codes(value: str) -> list[str]:
    codes = (_clean(code) for code in value.split(";") if _clean(code))
    return list(dict.fromkeys(codes))


def _clean(value: str) -> str:
    return " ".join(unicodedata.normalize("NFC", value).split())


def _is_missing(value: object) -> bool:
    return (
        value is None or value == "" or value == [] or value == DiscoveryRegion.UNKNOWN
    )


def _matches_regions(
    candidate: CandidateCompany,
    regions: set[DiscoveryRegion],
) -> bool:
    return candidate.region in regions or any(
        unit.region in regions and unit.active is not False
        for unit in candidate.establishment_units
    )


def _cursor_value(cursor: str | None) -> int:
    if cursor is None:
        return 0
    try:
        value = int(cursor)
    except ValueError as exc:
        raise BceCsvError("Invalid CSV source cursor.") from exc
    if value < 0:
        raise BceCsvError("Invalid CSV source cursor.")
    return value
