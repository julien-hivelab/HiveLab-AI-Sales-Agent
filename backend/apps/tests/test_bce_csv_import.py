import csv
import importlib
import json
import tracemalloc
from datetime import date
from io import StringIO
from zipfile import ZipFile

import pytest
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.utils import timezone

from apps.audit.models import AgentRun
from apps.campaigns.models import Campaign
from apps.companies.models import Company
from apps.discovery.bce_csv import (
    BCE_OPEN_DATA_FORMAT,
    BCE_OPEN_DATA_URL,
    BceCsvCompanySource,
    BceCsvFormatError,
    BceOpenDataCompanySource,
)
from apps.discovery.bce_csv_import import BceCsvImportService
from apps.discovery.models import (
    DataSource,
    EstablishmentUnit,
    SourceRecord,
    SourceRetentionPolicy,
)
from apps.discovery.retention import SourceRetentionError
from apps.discovery.schemas import CandidateQuery, DiscoveryRegion
from apps.discovery.services import DiscoveryService

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def approved_bce_retention_policy(settings):
    settings.BCE_OPEN_DATA_REUSE_APPROVED = True
    settings.BCE_OPEN_DATA_REUSE_APPROVAL_REFERENCE = "test-only"
    approver = get_user_model().objects.create_user(username="bce-policy-approver")
    SourceRetentionPolicy.objects.create(
        source_key="bce-csv",
        approved=True,
        approval_reference="test-only",
        approved_at=timezone.now(),
        approved_by=approver,
        source_records_retention_days=30,
        fingerprints_retention_days=30,
        company_data_retention_days=30,
        technical_metadata_retention_days=30,
        audit_metadata_retention_days=30,
    )


CSV_COLUMNS = [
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
]


def valid_bce(prefix: int) -> str:
    first_eight = f"{prefix:08d}"
    return f"{first_eight}{97 - (prefix % 97):02d}"


def csv_row(
    enterprise_number: str,
    name: str,
    *,
    entity_type: str = "legal_person",
    enterprise_status: str = "active",
    enterprise_region: str = "wallonia",
    address: str = "Rue Synthétique 1",
    postal_code: str = "5000",
    nace_codes: str = "62.01; 62.02",
    establishment_number: str = "",
    establishment_status: str = "",
    establishment_address: str = "",
    establishment_postal_code: str = "",
    establishment_region: str = "",
    establishment_nace_codes: str = "",
) -> dict[str, str]:
    return {
        "enterprise_number": enterprise_number,
        "enterprise_name": name,
        "entity_type": entity_type,
        "enterprise_status": enterprise_status,
        "enterprise_address": address,
        "enterprise_postal_code": postal_code,
        "enterprise_region": enterprise_region,
        "enterprise_nace_codes": nace_codes,
        "establishment_number": establishment_number,
        "establishment_status": establishment_status,
        "establishment_address": establishment_address,
        "establishment_postal_code": establishment_postal_code,
        "establishment_region": establishment_region,
        "establishment_nace_codes": establishment_nace_codes,
    }


def write_official_archive(path, enterprise_number, person_number=None):
    person_number = person_number or valid_bce(87654321)
    tables = {
        "meta.csv": (
            "Variable,Value\n"
            "SnapshotDate,24-11-2026\n"
            "ExtractTimestamp,25-11-2026 11:52:53\n"
            "ExtractType,full\n"
            "ExtractNumber,555\n"
            "Version,1.0.0\n"
        ),
        "enterprise.csv": (
            "EnterpriseNumber,Status,JuridicalSituation,TypeOfEnterprise,"
            "JuridicalForm,JuridicalFormCAC,StartDate\n"
            f"{enterprise_number},AC,000,2,014,014,2000-01-01\n"
            f"{person_number},AC,000,1,,,2000-01-01\n"
        ),
        "denomination.csv": (
            "EntityNumber,Language,TypeOfDenomination,Denomination\n"
            f"{enterprise_number},1,001,Synthetic Enterprise\n"
            f"{person_number},1,001,Private Person Synthetic\n"
        ),
        "address.csv": (
            "EntityNumber,TypeOfAddress,CountryNL,CountryFR,Zipcode,"
            "MunicipalityNL,MunicipalityFR,StreetNL,StreetFR,HouseNumber,"
            "Box,ExtraAddressInfo,DateStrikingOff\n"
            f"{enterprise_number},REGO,,,1000,Brussel,Bruxelles,Rue Test,"
            "Rue Test,1,,,\n"
            f"{person_number},REGO,,,1000,Brussel,Bruxelles,Rue Person,"
            "Rue Person,2,,,\n"
        ),
        "activity.csv": (
            "EntityNumber,ActivityGroup,NaceVersion,NaceCode,Classification\n"
            f"{enterprise_number},001,2025,46411,MAIN\n"
            f"{enterprise_number},001,2003,51900,MAIN\n"
        ),
        "contact.csv": (
            "EntityNumber,EntityContact,ContactType,Value\n"
            f"{enterprise_number},ENT,WEB,www.synthetic-enterprise.test\n"
            f"{enterprise_number},ENT,EMAIL,private@example.test\n"
            f"{enterprise_number},ENT,TEL,+32123456789\n"
            f"{person_number},ENT,WEB,www.must-not-be-read.test\n"
        ),
    }
    with ZipFile(path, "w") as archive:
        for filename, contents in tables.items():
            archive.writestr(filename, contents.encode("utf-8"))
    return person_number


def test_official_open_data_maps_only_selected_legal_entities(tmp_path):
    number = valid_bce(12345678)
    archive_path = tmp_path / "official-open-data.zip"
    person_number = write_official_archive(archive_path, number)

    source = BceOpenDataCompanySource(
        archive_path,
        enterprise_numbers=[number, person_number],
        postal_code_regions={"1000": DiscoveryRegion.BRUSSELS},
    )
    entries = list(source.iter_entries())

    assert entries[0].disposition == "candidate"
    candidate = entries[0].candidate
    assert candidate is not None
    assert candidate.enterprise_number == number
    assert candidate.name == "Synthetic Enterprise"
    assert candidate.active is True
    assert candidate.region == DiscoveryRegion.BRUSSELS
    assert candidate.nace_codes == ["46411"]
    assert str(candidate.website).rstrip("/") == "https://www.synthetic-enterprise.test"
    assert candidate.domain == "synthetic-enterprise.test"
    assert str(candidate.provenance.url) == BCE_OPEN_DATA_URL
    assert entries[1].disposition == "person_excluded"
    serialized = candidate.model_dump_json()
    assert "private@example.test" not in serialized
    assert "+32123456789" not in serialized
    assert "Private Person Synthetic" not in serialized


def test_official_open_data_import_persists_company_domain_and_provenance(tmp_path):
    number = valid_bce(12345678)
    archive_path = tmp_path / "official-open-data.zip"
    write_official_archive(archive_path, number)

    run, report = BceCsvImportService().run(
        archive_path,
        source_format=BCE_OPEN_DATA_FORMAT,
        enterprise_numbers=[number],
        postal_code_regions={"1000": DiscoveryRegion.BRUSSELS},
        batch_size=1,
        limit=1,
    )

    company = Company.objects.get(enterprise_number=number)
    record = SourceRecord.objects.get(company=company, source__source_type="bce_csv")
    assert report["created"] == 1
    assert run.input_data["format"] == BCE_OPEN_DATA_FORMAT
    assert company.domain == "synthetic-enterprise.test"
    assert company.website.rstrip("/") == "https://www.synthetic-enterprise.test"
    assert record.url == BCE_OPEN_DATA_URL
    assert record.metadata["format"] == BCE_OPEN_DATA_FORMAT
    assert "private@example.test" not in json.dumps(record.metadata)


def test_official_open_data_persistence_requires_license_acceptance_reference(
    tmp_path,
    settings,
):
    number = valid_bce(12345678)
    archive_path = tmp_path / "official-open-data.zip"
    write_official_archive(archive_path, number)
    settings.BCE_OPEN_DATA_REUSE_APPROVED = False
    settings.BCE_OPEN_DATA_REUSE_APPROVAL_REFERENCE = ""

    with pytest.raises(SourceRetentionError, match="license-acceptance reference"):
        BceCsvImportService().run(
            archive_path,
            source_format=BCE_OPEN_DATA_FORMAT,
            enterprise_numbers=[number],
            postal_code_regions={"1000": DiscoveryRegion.BRUSSELS},
            batch_size=1,
            limit=1,
        )

    assert not AgentRun.objects.filter(workflow_type="bce_csv_import").exists()
    assert not Company.objects.filter(enterprise_number=number).exists()


def write_csv(path, rows, *, encoding="utf-8-sig"):
    with path.open("w", newline="", encoding=encoding) as csv_file:
        writer = csv.DictWriter(csv_file, fieldnames=CSV_COLUMNS)
        writer.writeheader()
        writer.writerows(rows)
    return path


def run_import(path, **options):
    output = StringIO()
    call_command(
        "import_bce_csv",
        str(path),
        source_id="fixture-bce-v1",
        source_date="2026-01-15",
        stdout=output,
        **options,
    )
    run = AgentRun.objects.filter(workflow_type="bce_csv_import").latest("created_at")
    return run, output.getvalue()


def test_initial_import_persists_company_units_and_source_provenance(tmp_path):
    enterprise_number = valid_bce(12000001)
    path = write_csv(
        tmp_path / "initial.csv",
        [
            csv_row(
                enterprise_number,
                "Société Synthétique",
                establishment_number="2000000101",
                establishment_status="active",
                establishment_address="Rue Unité 1",
                establishment_postal_code="5000",
                establishment_region="wallonia",
                establishment_nace_codes="62.01",
            ),
            csv_row(
                enterprise_number,
                "Société Synthétique",
                establishment_number="2000000102",
                establishment_status="inactive",
                establishment_address="Rue Unité 2",
                establishment_postal_code="1000",
                establishment_region="brussels",
                establishment_nace_codes="62.02",
            ),
        ],
    )

    run, output = run_import(path, batch_size=1)

    company = Company.objects.get(enterprise_number=enterprise_number)
    assert company.name == "Société Synthétique"
    assert company.address == "Rue Synthétique 1"
    assert company.postal_code == "5000"
    assert company.region == "wallonia"
    assert company.is_active is True
    assert EstablishmentUnit.objects.filter(company=company).count() == 2
    unit = EstablishmentUnit.objects.get(establishment_number="2000000102")
    assert unit.is_active is False
    record = SourceRecord.objects.get(company=company)
    assert record.metadata["source_file_id"] == "fixture-bce-v1"
    assert record.metadata["source_date"] == "2026-01-15"
    assert len(record.metadata["source_file_sha256"]) == 64
    assert record.metadata["entity_type"] == "legal_person"
    assert record.metadata["establishment_numbers"] == [
        "2000000101",
        "2000000102",
    ]
    assert record.content_hash
    assert run.result_data["created"] == 1
    assert run.result_data["units_created"] == 2
    assert "SHA-256" in output


def test_identical_reimport_is_idempotent(tmp_path):
    enterprise_number = valid_bce(12000002)
    path = write_csv(
        tmp_path / "repeat.csv",
        [
            csv_row(
                enterprise_number,
                "Entreprise Répétable",
                establishment_number="2000000201",
                establishment_status="active",
                establishment_address="Adresse 1",
                establishment_postal_code="5000",
                establishment_region="wallonia",
            )
        ],
    )

    run_import(path, batch_size=1)
    _, output = run_import(path, batch_size=1)

    assert Company.objects.filter(enterprise_number=enterprise_number).count() == 1
    assert (
        EstablishmentUnit.objects.filter(establishment_number="2000000201").count() == 1
    )
    assert SourceRecord.objects.count() == 1
    assert DataSource.objects.count() == 1
    assert "Created: 0; updated: 0; unchanged: 1" in output
    assert "Duplicate BCE identities: 1" in output
    assert "duplicate provenance records: 1" in output


def test_update_does_not_clear_fields_absent_from_partial_source(tmp_path):
    enterprise_number = valid_bce(12000003)
    company = Company.objects.create(
        enterprise_number=enterprise_number,
        name="Ancien nom",
        address="Adresse conservée",
        postal_code="4000",
        region="wallonia",
        website="https://existing.example.test",
    )
    path = write_csv(
        tmp_path / "partial.csv",
        [
            csv_row(
                enterprise_number,
                "Nom mis à jour",
                address="",
                postal_code="",
                nace_codes="",
            )
        ],
    )

    run, _ = run_import(path)

    company.refresh_from_db()
    assert company.name == "Nom mis à jour"
    assert company.address == "Adresse conservée"
    assert company.postal_code == "4000"
    assert company.website == "https://existing.example.test"
    assert run.result_data["updated"] == 1


def test_flemish_head_office_is_included_for_walloon_establishment(tmp_path):
    enterprise_number = valid_bce(12000004)
    path = write_csv(
        tmp_path / "cross-region.csv",
        [
            csv_row(
                enterprise_number,
                "Groupe multi-région",
                enterprise_region="flanders",
                establishment_number="2000000401",
                establishment_status="active",
                establishment_address="Rue de Wallonie",
                establishment_postal_code="5000",
                establishment_region="wallonia",
            )
        ],
    )
    source = BceCsvCompanySource(path)
    page = source.discover(CandidateQuery(regions=[DiscoveryRegion.WALLONIA], limit=10))

    assert len(page.items) == 1
    assert page.items[0].region == DiscoveryRegion.FLANDERS
    run, _ = run_import(path)
    company = Company.objects.get(enterprise_number=enterprise_number)
    assert company.region == "flanders"
    assert company.establishment_units.get().region == "wallonia"
    assert run.result_data["created"] == 1


def test_csv_company_source_paginates_with_sequential_cursors(tmp_path):
    path = write_csv(
        tmp_path / "pages.csv",
        [
            csv_row(valid_bce(12000016), "Première société"),
            csv_row(valid_bce(12000017), "Deuxième société"),
        ],
    )
    source = BceCsvCompanySource(path)
    query = CandidateQuery(regions=[DiscoveryRegion.WALLONIA], limit=1)

    first = source.discover(query)
    second = source.discover(query.model_copy(update={"cursor": first.next_cursor}))
    last = source.discover(query.model_copy(update={"cursor": second.next_cursor}))

    assert first.items[0].name == "Première société"
    assert first.next_cursor == "1"
    assert second.items[0].name == "Deuxième société"
    assert second.next_cursor == "2"
    assert last.items == []
    assert last.next_cursor is None


def test_csv_source_can_be_passed_to_existing_discovery_service(tmp_path):
    call_command("seed_campaigns", verbosity=0)
    campaign = Campaign.objects.get(segment=Campaign.Segment.ODOO)
    campaign.filters["discovery"]["sector_categories"] = []
    campaign.filters["discovery"]["nace_codes"] = ["62.01"]
    campaign.save(update_fields=["filters"])
    enterprise_number = valid_bce(12000020)
    path = write_csv(
        tmp_path / "discovery-source.csv",
        [
            csv_row(
                enterprise_number,
                "Odoo Integrator Wallonie",
                enterprise_region="flanders",
                nace_codes="62.01",
                establishment_number="2000002001",
                establishment_status="active",
                establishment_address="Rue de Wallonie",
                establishment_postal_code="5000",
                establishment_region="wallonia",
            )
        ],
    )

    run, report = DiscoveryService().run(
        regions=[DiscoveryRegion.WALLONIA],
        campaign_segments=[Campaign.Segment.ODOO],
        limit=10,
        dry_run=False,
        company_source=BceCsvCompanySource(path),
    )

    company = Company.objects.get(enterprise_number=enterprise_number)
    assert run.status == AgentRun.Status.COMPLETED
    assert report["created"] == 1
    assert company.region == "flanders"
    assert company.establishment_units.get().region == "wallonia"


def test_directory_import_processes_csv_files_in_stable_order(tmp_path):
    first = write_csv(
        tmp_path / "a.csv",
        [csv_row(valid_bce(12000018), "A société")],
    )
    second = write_csv(
        tmp_path / "b.csv",
        [csv_row(valid_bce(12000019), "B société")],
    )

    output = StringIO()
    call_command(
        "import_bce_csv",
        str(tmp_path),
        source_id="directory-fixture",
        source_date="2026-01-15",
        stdout=output,
    )

    assert Company.objects.count() == 2
    runs = AgentRun.objects.filter(workflow_type="bce_csv_import").order_by(
        "input_data__source_file_id"
    )
    assert list(runs.values_list("input_data__source_file_id", flat=True)) == [
        "directory-fixture/a.csv",
        "directory-fixture/b.csv",
    ]
    assert first.exists() and second.exists()


def test_invalid_numbers_persons_unknown_types_and_other_regions_are_excluded(
    tmp_path,
):
    path = write_csv(
        tmp_path / "filters.csv",
        [
            csv_row("123", "Numéro invalide"),
            csv_row(
                valid_bce(12000005),
                "Personne physique synthétique",
                entity_type="natural_person",
            ),
            csv_row(
                valid_bce(12000006),
                "Type non confirmé",
                entity_type="unknown",
            ),
            csv_row(
                valid_bce(12000007),
                "Entreprise hors zone",
                enterprise_region="flanders",
            ),
        ],
    )

    run, _ = run_import(path)

    assert Company.objects.count() == 0
    assert SourceRecord.objects.count() == 0
    assert run.result_data["invalid_enterprise_numbers"] == 1
    assert run.result_data["persons_excluded"] == 1
    assert run.result_data["unknown_entity_type_excluded"] == 1
    assert run.result_data["filtered_out"] == 1
    assert run.result_data["rejected"] == 1


def test_dry_run_persists_only_agent_run(tmp_path):
    path = write_csv(
        tmp_path / "dry-run.csv",
        [
            csv_row(
                valid_bce(12000008),
                "Entreprise dry-run",
                establishment_number="2000000801",
                establishment_status="active",
                establishment_address="Adresse",
                establishment_postal_code="5000",
                establishment_region="wallonia",
            )
        ],
    )

    run, output = run_import(path, batch_size=1, dry_run=True)

    assert Company.objects.count() == 0
    assert EstablishmentUnit.objects.count() == 0
    assert DataSource.objects.count() == 0
    assert SourceRecord.objects.count() == 0
    assert AgentRun.objects.filter(workflow_type="bce_csv_import").count() == 1
    assert run.result_data["would_create"] == 1
    assert "Would create: 1" in output


def test_duplicate_units_and_noncontiguous_company_rows_are_deduplicated(tmp_path):
    enterprise_number = valid_bce(12000009)
    path = write_csv(
        tmp_path / "duplicates.csv",
        [
            csv_row(
                enterprise_number,
                "Entreprise doublonnée",
                establishment_number="2000000901",
                establishment_status="active",
                establishment_address="Adresse unité",
                establishment_postal_code="5000",
                establishment_region="wallonia",
            ),
            csv_row(
                enterprise_number,
                "Entreprise doublonnée",
                establishment_number="2000000901",
                establishment_status="active",
                establishment_address="Adresse unité",
                establishment_postal_code="5000",
                establishment_region="wallonia",
            ),
            csv_row(valid_bce(12000010), "Entreprise intercalaire"),
            csv_row(
                enterprise_number,
                "Entreprise doublonnée",
                establishment_number="2000000902",
                establishment_status="active",
                establishment_address="Deuxième unité",
                establishment_postal_code="1000",
                establishment_region="brussels",
            ),
        ],
    )

    run, _ = run_import(path, batch_size=1)

    company = Company.objects.get(enterprise_number=enterprise_number)
    assert EstablishmentUnit.objects.filter(company=company).count() == 2
    assert SourceRecord.objects.filter(company=company).count() == 2
    assert run.result_data["duplicate_units"] == 1
    assert run.result_data["duplicates"] == 1
    assert run.result_data["duplicate_source_records"] == 0


def test_failed_batch_can_resume_without_duplicate_writes(tmp_path, monkeypatch):
    first_number = valid_bce(12000011)
    second_number = valid_bce(12000012)
    path = write_csv(
        tmp_path / "resume.csv",
        [
            csv_row(first_number, "Première entreprise"),
            csv_row(second_number, "Deuxième entreprise"),
        ],
    )
    module = importlib.import_module("apps.discovery.bce_csv_import")
    original = module._upsert_source_record

    def fail_on_second(**kwargs):
        if kwargs["candidate"].enterprise_number == second_number:
            raise RuntimeError("simulated interruption")
        return original(**kwargs)

    monkeypatch.setattr(module, "_upsert_source_record", fail_on_second)
    service = BceCsvImportService()
    import_options = {
        "source_file_id": "resume-fixture",
        "source_date": date(2026, 1, 15),
        "batch_size": 1,
        "limit": 10,
    }
    with pytest.raises(RuntimeError, match="simulated interruption"):
        service.run(path, **import_options)

    run = AgentRun.objects.get(workflow_type="bce_csv_import")
    assert run.status == AgentRun.Status.FAILED
    assert Company.objects.count() == 1
    assert SourceRecord.objects.count() == 1
    monkeypatch.setattr(module, "_upsert_source_record", original)

    resumed_run, report = service.run(path, resume=True, **import_options)

    assert resumed_run.pk == run.pk
    assert resumed_run.status == AgentRun.Status.COMPLETED
    assert Company.objects.count() == 2
    assert SourceRecord.objects.count() == 2
    assert report["created"] == 1
    assert report["unchanged"] == 1


def test_malformed_csv_fails_and_keeps_only_committed_batches(tmp_path):
    path = tmp_path / "malformed.csv"
    with path.open("w", newline="", encoding="utf-8") as csv_file:
        writer = csv.DictWriter(csv_file, fieldnames=CSV_COLUMNS)
        writer.writeheader()
        writer.writerow(csv_row(valid_bce(12000013), "Entreprise valide"))
        writer.writerow(csv_row(valid_bce(12000014), "Entreprise suivante"))
        csv_file.write('"unterminated,"quoted field\n')

    with pytest.raises(BceCsvFormatError, match="Malformed CSV"):
        BceCsvImportService().run(
            path,
            source_file_id="malformed",
            source_date=date(2026, 1, 15),
            batch_size=1,
        )

    assert Company.objects.count() == 1
    assert SourceRecord.objects.count() == 1
    assert AgentRun.objects.get(workflow_type="bce_csv_import").status == (
        AgentRun.Status.FAILED
    )


def test_wrong_headers_and_cp1252_encoding_are_handled_explicitly(tmp_path):
    wrong_headers = tmp_path / "wrong-headers.csv"
    wrong_headers.write_text("official_enterprise_id,name\n1,Not official\n")
    with pytest.raises(BceCsvFormatError, match="missing required columns"):
        list(BceCsvCompanySource(wrong_headers).iter_entries())

    cp1252_path = write_csv(
        tmp_path / "cp1252.csv",
        [csv_row(valid_bce(12000015), "Société à encodage CP1252")],
        encoding="cp1252",
    )
    source = BceCsvCompanySource(cp1252_path, encoding="cp1252")
    entries = list(source.iter_entries())
    assert entries[0].candidate.name == "Société à encodage CP1252"


def test_large_synthetic_fixture_is_processed_incrementally(tmp_path):
    path = tmp_path / "large-synthetic.csv"
    total = 25000
    with path.open("w", newline="", encoding="utf-8") as csv_file:
        writer = csv.DictWriter(csv_file, fieldnames=CSV_COLUMNS)
        writer.writeheader()
        for index in range(total):
            writer.writerow(
                csv_row(
                    valid_bce(20000000 + index),
                    f"Entreprise synthétique {index}",
                )
            )

    tracemalloc.start()
    source = BceCsvCompanySource(path, encoding="utf-8")
    count = sum(1 for entry in source.iter_entries() if entry.candidate is not None)
    _, peak_bytes = tracemalloc.get_traced_memory()
    tracemalloc.stop()

    assert count == total
    assert source.rows_read == total
    assert peak_bytes < 8 * 1024 * 1024
