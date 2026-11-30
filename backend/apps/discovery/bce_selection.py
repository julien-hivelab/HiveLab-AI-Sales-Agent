import csv
from collections import defaultdict
from io import TextIOWrapper
from pathlib import Path
from zipfile import ZipFile

from apps.audit.models import AgentRun
from apps.companies.models import Company
from apps.discovery.bce_csv import _normalize_bce_website, _website_domain
from apps.discovery.bce_pilot import BCE_PILOT_POSTAL_CODE_REGIONS
from apps.discovery.management.commands.run_bce_pilot import _matches_s2p13_segment
from apps.discovery.schemas import DiscoveryRegion


def _rows(archive: ZipFile, name: str):
    with TextIOWrapper(archive.open(name), encoding="utf-8-sig", newline="") as stream:
        yield from csv.DictReader(stream)


def _number(value: str) -> str:
    return "".join(character for character in value if character.isdigit())


def select_bce_numbers(
    archive_path: str | Path,
    *,
    quotas: dict[str, int],
    regions: list[DiscoveryRegion],
) -> dict[str, list[str]]:
    """Select new BCE entities with one website and an unambiguous registered region."""
    valid_segments = {"retail", "wholesale", "industry", "all"}
    if (
        not quotas
        or set(quotas) - valid_segments
        or ("all" in quotas and len(quotas) != 1)
    ):
        raise ValueError("Unknown or empty BCE selection segments.")
    if any(
        isinstance(value, bool) or not isinstance(value, int) or value < 0
        for value in quotas.values()
    ):
        raise ValueError("Selection quotas must be non-negative integers.")
    if (
        sum(quotas.values()) > 100
        or not regions
        or set(regions) - {DiscoveryRegion.WALLONIA, DiscoveryRegion.BRUSSELS}
    ):
        raise ValueError("Select at most 100 companies in Wallonia or Brussels.")

    excluded_numbers = set(
        Company.objects.exclude(enterprise_number__isnull=True).values_list(
            "enterprise_number", flat=True
        )
    )
    excluded_domains = {
        domain.casefold().rstrip(".").removeprefix("www.")
        for domain in Company.objects.exclude(domain="").values_list(
            "domain", flat=True
        )
    }
    for data in AgentRun.objects.values_list("result_data", flat=True).iterator():
        if not isinstance(data, dict):
            continue
        diagnostics = data.get("company_diagnostics", [])
        if not isinstance(diagnostics, list):
            continue
        for diagnostic in diagnostics:
            if isinstance(diagnostic, dict) and diagnostic.get("enterprise_number"):
                excluded_numbers.add(str(diagnostic["enterprise_number"]))

    with ZipFile(archive_path) as archive:
        websites = defaultdict(set)
        for row in _rows(archive, "contact.csv"):
            number = _number(row["EntityNumber"])
            if (
                number not in excluded_numbers
                and row["EntityContact"] == "ENT"
                and row["ContactType"] == "WEB"
            ):
                url = _normalize_bce_website(row["Value"])
                if url:
                    websites[number].add(url)
        websites = {
            key: next(iter(value)) for key, value in websites.items() if len(value) == 1
        }
        active = {
            _number(row["EnterpriseNumber"])
            for row in _rows(archive, "enterprise.csv")
            if row["Status"] == "AC"
            and row["TypeOfEnterprise"] == "2"
            and _number(row["EnterpriseNumber"]) in websites
        }
        addresses = defaultdict(set)
        for row in _rows(archive, "address.csv"):
            number = _number(row["EntityNumber"])
            if (
                number in active
                and row["TypeOfAddress"] == "REGO"
                and not row["DateStrikingOff"]
            ):
                addresses[number].add(tuple(sorted(row.items())))
        regional = {
            number
            for number, rows in addresses.items()
            if len(rows) == 1
            and BCE_PILOT_POSTAL_CODE_REGIONS.get(dict(next(iter(rows)))["Zipcode"])
            in regions
        }
        names = defaultdict(set)
        for row in _rows(archive, "denomination.csv"):
            number = _number(row["EntityNumber"])
            if number in regional and row["TypeOfDenomination"] == "001":
                name = row["Denomination"].strip()
                if name:
                    names[number].add(name)
        regional = {number for number in regional if names[number]}
        versions = {}
        codes = defaultdict(list)
        for row in _rows(archive, "activity.csv"):
            number = _number(row["EntityNumber"])
            if number not in regional or row["Classification"] != "MAIN":
                continue
            try:
                version = int(row["NaceVersion"])
            except ValueError:
                continue
            if version > versions.get(number, 0):
                versions[number] = version
                codes[number] = []
            if version == versions.get(number):
                codes[number].append(row["NaceCode"])

    result = {segment: [] for segment in quotas}
    chosen_numbers = set()
    chosen_domains = set(excluded_domains)
    for segment, quota in quotas.items():
        for number in sorted(regional):
            if len(result[segment]) >= quota:
                break
            domain = _website_domain(websites[number])
            if (
                number in chosen_numbers
                or not domain
                or domain in chosen_domains
                or (
                    segment != "all"
                    and not _matches_s2p13_segment(codes[number], segment)
                )
            ):
                continue
            result[segment].append(number)
            chosen_numbers.add(number)
            chosen_domains.add(domain)
        if len(result[segment]) != quota:
            raise ValueError(
                f"Only {len(result[segment])} eligible {segment} companies found; "
                f"{quota} required."
            )
    return result
