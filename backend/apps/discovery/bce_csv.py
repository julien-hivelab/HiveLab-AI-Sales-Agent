import csv
import hashlib
import re
import unicodedata
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time
from io import TextIOWrapper
from pathlib import Path
from urllib.parse import urlsplit
from zipfile import BadZipFile, ZipFile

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
BCE_OPEN_DATA_FORMAT = "kbo-open-data-1.0.0"
BCE_OPEN_DATA_URL = (
    "https://economie.fgov.be/fr/themes/entreprises/banque-carrefour-des/"
    "services-pour-tous/reutilisation-de-donnees/banque-carrefour-des-0"
)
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
    format = BCE_CSV_FORMAT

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


class BceOpenDataCompanySource:
    """Read selected legal entities from the official BCE Open Data ZIP format."""

    provider_name = "bce_csv"
    format = BCE_OPEN_DATA_FORMAT

    _REQUIRED_COLUMNS = {
        "enterprise.csv": {
            "EnterpriseNumber",
            "Status",
            "TypeOfEnterprise",
        },
        "denomination.csv": {
            "EntityNumber",
            "TypeOfDenomination",
            "Denomination",
        },
        "address.csv": {
            "EntityNumber",
            "TypeOfAddress",
            "Zipcode",
            "MunicipalityFR",
            "StreetFR",
            "HouseNumber",
            "Box",
            "DateStrikingOff",
        },
        "activity.csv": {
            "EntityNumber",
            "NaceVersion",
            "NaceCode",
            "Classification",
        },
        "contact.csv": {
            "EntityNumber",
            "EntityContact",
            "ContactType",
            "Value",
        },
        "meta.csv": {"Variable", "Value"},
    }

    def __init__(
        self,
        path: str | Path,
        *,
        enterprise_numbers: list[str],
        source_file_id: str | None = None,
        source_date: date | None = None,
        postal_code_regions: dict[str, DiscoveryRegion] | None = None,
    ) -> None:
        normalized_numbers = [_normalize_bce(value) for value in enterprise_numbers]
        if not normalized_numbers or len(normalized_numbers) > 10:
            raise BceCsvError(
                "Official BCE pilot imports require between 1 and 10 enterprise "
                "numbers."
            )
        if len(set(normalized_numbers)) != len(normalized_numbers):
            raise BceCsvError("Enterprise numbers must be unique.")

        path = Path(path).resolve()
        if not path.is_file():
            raise BceCsvError(f"Open Data archive not found: {path}")
        try:
            with ZipFile(path) as archive:
                meta = self._read_meta(archive)
        except BadZipFile as exc:
            raise BceCsvFormatError(
                "Official BCE Open Data input must be a ZIP."
            ) from exc
        if meta.get("Version") != "1.0.0":
            raise BceCsvFormatError(
                "Unsupported BCE Open Data version; expected the documented 1.0.0 "
                "schema."
            )
        if meta.get("ExtractType") != "full":
            raise BceCsvFormatError(
                "Only a full BCE Open Data snapshot is supported; delta semantics "
                "are not inferred."
            )
        snapshot_date = _parse_bce_snapshot_date(meta.get("SnapshotDate", ""))
        if source_date is not None and source_date != snapshot_date:
            raise BceCsvError(
                "The requested source date differs from the official SnapshotDate."
            )
        self.file = BceCsvFile.from_path(
            path,
            source_file_id=(
                source_file_id
                or (
                    "kbo-open-data-"
                    f"{meta.get('ExtractNumber', snapshot_date.isoformat())}"
                )
            ),
            source_date=snapshot_date,
        )
        self.enterprise_numbers = tuple(normalized_numbers)
        self.postal_code_regions = postal_code_regions or {}
        self.rows_read = 0
        self._entry_iterator: Iterator[BceCsvEntry] | None = None
        self._returned = 0
        self._finished = False

    @classmethod
    def _find_member(cls, archive: ZipFile, filename: str) -> str:
        matches = [
            member
            for member in archive.namelist()
            if Path(member).name.casefold() == filename.casefold()
        ]
        if len(matches) != 1:
            raise BceCsvFormatError(
                f"Expected exactly one {filename} in the BCE Open Data ZIP."
            )
        return matches[0]

    @classmethod
    def _iter_rows(
        cls,
        archive: ZipFile,
        filename: str,
        *,
        selected: set[str] | None = None,
        number_column: str = "EntityNumber",
    ):
        member = cls._find_member(archive, filename)
        try:
            with TextIOWrapper(
                archive.open(member),
                encoding="utf-8-sig",
                errors="strict",
                newline="",
            ) as file:
                reader = csv.DictReader(file, strict=True)
                headers = set(reader.fieldnames or ())
                missing = cls._REQUIRED_COLUMNS[filename] - headers
                if missing:
                    raise BceCsvFormatError(
                        f"{filename} is missing required columns: "
                        + ", ".join(sorted(missing))
                    )
                for row in reader:
                    if None in row or any(value is None for value in row.values()):
                        raise BceCsvFormatError(
                            f"Malformed row in official BCE file {filename}."
                        )
                    if (
                        selected is not None
                        and _digits_only(row[number_column]) not in selected
                    ):
                        continue
                    yield {
                        key: _clean(value or "")
                        for key, value in row.items()
                        if key is not None
                    }
        except (UnicodeDecodeError, csv.Error) as exc:
            raise BceCsvFormatError(
                f"Malformed official BCE file {filename}: {exc}"
            ) from exc

    @classmethod
    def _read_meta(cls, archive: ZipFile) -> dict[str, str]:
        metadata = {}
        for row in cls._iter_rows(archive, "meta.csv"):
            metadata[row["Variable"]] = row["Value"]
        required = {"SnapshotDate", "ExtractType", "ExtractNumber", "Version"}
        missing = required - metadata.keys()
        if missing:
            raise BceCsvFormatError(
                "meta.csv is missing required values: " + ", ".join(sorted(missing))
            )
        return metadata

    def iter_entries(self) -> Iterator[BceCsvEntry]:
        requested = set(self.enterprise_numbers)
        enterprise_rows = {}
        denominations: dict[str, str] = {}
        addresses: dict[str, dict[str, str]] = {}
        activities: dict[str, list[tuple[int, str]]] = {}
        websites: dict[str, set[str]] = {}

        with ZipFile(self.file.path) as archive:
            for row in self._iter_rows(
                archive,
                "enterprise.csv",
                selected=requested,
                number_column="EnterpriseNumber",
            ):
                number = _digits_only(row["EnterpriseNumber"])
                if number not in requested:
                    continue
                normalized = _normalize_bce(row["EnterpriseNumber"])
                if normalized in enterprise_rows:
                    raise BceCsvFormatError(
                        "Duplicate enterprise number in enterprise.csv."
                    )
                enterprise_rows[normalized] = row

            missing = requested - enterprise_rows.keys()
            if missing:
                raise BceCsvError(
                    "Selected enterprise number(s) are absent from this snapshot."
                )
            legal_entities = {
                number
                for number, row in enterprise_rows.items()
                if row["TypeOfEnterprise"] == "2" and row["Status"] == "AC"
            }

            for row in self._iter_rows(
                archive, "denomination.csv", selected=legal_entities
            ):
                number = _digits_only(row["EntityNumber"])
                if (
                    number in legal_entities
                    and row["TypeOfDenomination"] == "001"
                    and row["Denomination"]
                ):
                    denominations.setdefault(number, row["Denomination"])

            for row in self._iter_rows(archive, "address.csv", selected=legal_entities):
                number = _digits_only(row["EntityNumber"])
                if (
                    number not in legal_entities
                    or row["TypeOfAddress"] != "REGO"
                    or row["DateStrikingOff"]
                ):
                    continue
                existing = addresses.get(number)
                if existing is not None and existing != row:
                    raise BceCsvFormatError(
                        "Multiple active registered addresses are ambiguous."
                    )
                addresses[number] = row

            for row in self._iter_rows(
                archive, "activity.csv", selected=legal_entities
            ):
                number = _digits_only(row["EntityNumber"])
                if number not in legal_entities or row["Classification"] != "MAIN":
                    continue
                try:
                    version = int(row["NaceVersion"])
                except ValueError as exc:
                    raise BceCsvFormatError(
                        "activity.csv contains a non-numeric NaceVersion."
                    ) from exc
                activities.setdefault(number, []).append((version, row["NaceCode"]))

            for row in self._iter_rows(archive, "contact.csv", selected=legal_entities):
                number = _digits_only(row["EntityNumber"])
                if (
                    number in legal_entities
                    and row["EntityContact"] == "ENT"
                    and row["ContactType"] == "WEB"
                ):
                    website = _normalize_bce_website(row["Value"])
                    if website:
                        websites.setdefault(number, set()).add(website)

        for index, number in enumerate(self.enterprise_numbers, start=1):
            row = enterprise_rows[number]
            entity_type = (
                "legal_person"
                if row["TypeOfEnterprise"] == "2"
                else "natural_person"
                if row["TypeOfEnterprise"] == "1"
                else "unknown"
            )
            if entity_type == "natural_person":
                disposition = "person_excluded"
            elif entity_type != "legal_person":
                disposition = "unknown_entity_type_excluded"
            elif row["Status"] != "AC":
                disposition = "inactive_excluded"
            else:
                denomination = denominations.get(number, "")
                address = addresses.get(number)
                nace_codes = _official_nace_codes(activities.get(number, []))
                if not denomination or address is None:
                    disposition = "rejected"
                    reason = "missing_official_name_or_registered_address"
                else:
                    postcode = address["Zipcode"]
                    website_values = websites.get(number, set())
                    website = (
                        next(iter(website_values)) if len(website_values) == 1 else ""
                    )
                    parts = [
                        address["StreetFR"],
                        address["HouseNumber"],
                        address["Box"],
                        address["MunicipalityFR"],
                    ]
                    address_text = " ".join(part for part in parts if part).strip()
                    try:
                        candidate = CandidateCompany(
                            external_id=f"{self.file.source_file_id}:{number}",
                            name=denomination,
                            enterprise_number=number,
                            address=address_text,
                            postal_code=postcode,
                            domain=_website_domain(website),
                            website=website or None,
                            region=self.postal_code_regions.get(
                                postcode,
                                DiscoveryRegion.UNKNOWN,
                            ),
                            active=True,
                            nace_codes=nace_codes,
                            provenance=SourceProvenance(
                                source_key="bce-csv",
                                external_id=(f"{self.file.source_file_id}:{number}"),
                                url=BCE_OPEN_DATA_URL,
                                title=(
                                    "BCE Open Data snapshot "
                                    f"{self.file.source_date.isoformat()}"
                                ),
                                retrieved_at=self.file.retrieved_at,
                                excerpt=(
                                    "Données officielles BCE; seules les données "
                                    "de personnes morales sélectionnées sont lues."
                                ),
                            ),
                        )
                    except (PydanticValidationError, ValueError) as exc:
                        disposition = "rejected"
                        reason = f"invalid_candidate: {exc}"
                    else:
                        disposition = "candidate"
                        reason = ""
            self.rows_read = index
            yield BceCsvEntry(
                candidate=candidate if disposition == "candidate" else None,
                first_data_row=index,
                last_data_row=index,
                disposition=disposition,
                reason=reason if disposition == "rejected" else "",
                entity_type=entity_type,
            )

    def discover(self, query: CandidateQuery) -> ProviderPage[CandidateCompany]:
        if query.limit < 1:
            raise BceCsvError("Page limit must be positive.")
        cursor = _cursor_value(query.cursor)
        if cursor != self._returned:
            raise BceCsvError("Open Data source cursors must be consumed sequentially.")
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


def _digits_only(value: str) -> str:
    return "".join(character for character in value if character.isdigit())


def _parse_bce_snapshot_date(value: str) -> date:
    try:
        return datetime.strptime(value, "%d-%m-%Y").date()
    except ValueError as exc:
        raise BceCsvFormatError("Invalid BCE SnapshotDate in meta.csv.") from exc


def _official_nace_codes(values: list[tuple[int, str]]) -> list[str]:
    if not values:
        return []
    latest_version = max(version for version, _ in values)
    return list(
        dict.fromkeys(
            code for version, code in values if version == latest_version and code
        )
    )


def _normalize_bce_website(value: str) -> str:
    value = _clean(value)
    if not value:
        return ""
    if "://" not in value:
        value = f"https://{value}"
    try:
        parts = urlsplit(value)
        if (
            parts.scheme.casefold() not in {"http", "https"}
            or not parts.hostname
            or parts.username is not None
            or parts.password is not None
        ):
            return ""
        return value
    except ValueError:
        return ""


def _website_domain(value: str) -> str:
    if not value:
        return ""
    parts = urlsplit(value)
    hostname = (parts.hostname or "").casefold().rstrip(".")
    return hostname[4:] if hostname.startswith("www.") else hostname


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
