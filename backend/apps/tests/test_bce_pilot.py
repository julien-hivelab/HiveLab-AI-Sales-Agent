import io
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from zipfile import ZipFile

from django.contrib.auth import get_user_model
from django.core.management import CommandError, call_command
from django.test import TransactionTestCase, override_settings
from django.utils import timezone

from apps.audit.models import AgentRun
from apps.companies.models import Company
from apps.discovery.bce_csv import BCE_OPEN_DATA_URL
from apps.discovery.bce_pilot import (
    BcePilotDryRunWebsiteClient,
    bce_pilot_query_plan,
)
from apps.discovery.models import DiscoveryCandidate, SourceRetentionPolicy
from apps.discovery.providers import BceWebsiteProvider, WebSearchProviderError
from apps.discovery.safe_http import SafeWebsiteHttpClient, WebsiteFetchError
from apps.discovery.schemas import (
    CandidateCompany,
    DiscoveryLanguage,
    DiscoveryRegion,
    SearchQuery,
    SourceProvenance,
)
from apps.discovery.website_enrichment import DiscoveredPageEnrichment


def _bce_number(first_eight: int) -> str:
    first = f"{first_eight:08d}"
    return f"{first}{97 - first_eight % 97:02d}"


def _write_archive(path: Path, enterprise_number: str) -> None:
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
        ),
        "denomination.csv": (
            "EntityNumber,Language,TypeOfDenomination,Denomination\n"
            f"{enterprise_number},1,001,Synthetic Enterprise\n"
        ),
        "address.csv": (
            "EntityNumber,TypeOfAddress,CountryNL,CountryFR,Zipcode,"
            "MunicipalityNL,MunicipalityFR,StreetNL,StreetFR,HouseNumber,"
            "Box,ExtraAddressInfo,DateStrikingOff\n"
            f"{enterprise_number},REGO,,,1000,Brussel,Bruxelles,Rue Test,"
            "Rue Test,1,,,\n"
        ),
        "activity.csv": (
            "EntityNumber,ActivityGroup,NaceVersion,NaceCode,Classification\n"
            f"{enterprise_number},001,2025,47110,MAIN\n"
        ),
        "contact.csv": (
            "EntityNumber,EntityContact,ContactType,Value\n"
            f"{enterprise_number},ENT,WEB,synthetic-enterprise.test\n"
        ),
    }
    with ZipFile(path, "w") as archive:
        for filename, contents in tables.items():
            archive.writestr(filename, contents.encode())


class BcePilotUnitTests(unittest.TestCase):
    def _company(
        self,
        *,
        number: str,
        name: str,
        domain: str,
        region: DiscoveryRegion,
    ) -> CandidateCompany:
        return CandidateCompany(
            external_id=f"pilot:{number}",
            name=name,
            enterprise_number=number,
            domain=domain,
            website=f"https://{domain}/",
            region=region,
            active=True,
            provenance=SourceProvenance(
                source_key="bce-csv",
                external_id=f"pilot:{number}",
                url=BCE_OPEN_DATA_URL,
                retrieved_at=timezone.now(),
            ),
        )

    def test_provider_returns_only_companies_in_the_query_region(self):
        brussels = self._company(
            number=_bce_number(12345678),
            name="Brussels Company",
            domain="brussels.example.test",
            region=DiscoveryRegion.BRUSSELS,
        )
        wallonia = self._company(
            number=_bce_number(12345679),
            name="Wallonia Company",
            domain="wallonia.example.test",
            region=DiscoveryRegion.WALLONIA,
        )

        page = BceWebsiteProvider([brussels, wallonia]).search(
            [
                SearchQuery(
                    campaign="retail",
                    region=DiscoveryRegion.BRUSSELS,
                    language=DiscoveryLanguage.ENGLISH,
                    query="declared website",
                )
            ],
            limit=20,
        )

        self.assertEqual(len(page.items), 1)
        self.assertEqual(str(page.items[0].url), str(brussels.website))
        with self.assertRaises(WebSearchProviderError):
            BceWebsiteProvider([brussels]).search(
                [
                    SearchQuery(
                        campaign="retail",
                        region=DiscoveryRegion.BRUSSELS,
                        language=DiscoveryLanguage.ENGLISH,
                        query="declared website",
                    )
                ],
                limit=20,
                cursor="next",
            )

    def test_query_plan_has_six_queries_for_two_regions(self):
        companies = [
            self._company(
                number=_bce_number(12345678),
                name="Brussels Company",
                domain="brussels.example.test",
                region=DiscoveryRegion.BRUSSELS,
            ),
            self._company(
                number=_bce_number(12345679),
                name="Wallonia Company",
                domain="wallonia.example.test",
                region=DiscoveryRegion.WALLONIA,
            ),
        ]

        queries = bce_pilot_query_plan(companies)

        self.assertEqual(len(queries), 6)
        self.assertEqual(
            {query.campaign for query in queries},
            {"odoo", "retail", "industry"},
        )
        self.assertEqual(
            {query.region for query in queries},
            {DiscoveryRegion.BRUSSELS, DiscoveryRegion.WALLONIA},
        )

    def test_simulated_website_client_rejects_unselected_domains(self):
        company = self._company(
            number=_bce_number(12345678),
            name="Synthetic Enterprise",
            domain="synthetic-enterprise.test",
            region=DiscoveryRegion.BRUSSELS,
        )
        client = BcePilotDryRunWebsiteClient([company])

        page = DiscoveredPageEnrichment().inspect(
            str(company.website),
            client=client,
            simulation=True,
        )

        self.assertEqual(page.site_name, company.name)
        self.assertNotIn("Brussels", page.page_text)
        self.assertEqual(client.requests_made, 2)
        with self.assertRaisesRegex(WebsiteFetchError, "explicitly declared"):
            DiscoveredPageEnrichment().inspect(
                "https://not-selected.test/",
                client=client,
                simulation=True,
            )


@override_settings(
    BCE_OPEN_DATA_REUSE_APPROVED=True,
    BCE_OPEN_DATA_REUSE_APPROVAL_REFERENCE="test-only",
    WEB_SEARCH_ENABLED=False,
    DISCOVERY_ORIGINAL_PAGE_FETCH_ENABLED=False,
    DISCOVERY_WORKER_QUEUES=("discovery", "research"),
)
class BcePilotCommandTests(TransactionTestCase):
    def setUp(self):
        self.enterprise_number = _bce_number(12345678)
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.archive_path = Path(self.temp_dir.name) / "official-open-data.zip"
        _write_archive(self.archive_path, self.enterprise_number)

        approver = get_user_model().objects.create_user(
            username="bce-pilot-retention-approver"
        )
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
        call_command("seed_campaigns", verbosity=0)

    def test_dry_run_runs_pipeline_without_live_http_or_persisted_writes(self):
        with (
            patch(
                "apps.discovery.pilot_preflight.run_retention_purge",
                return_value=SimpleNamespace(status="succeeded"),
            ),
            patch.object(
                SafeWebsiteHttpClient,
                "get",
                side_effect=AssertionError("Dry-run attempted live HTTP"),
            ),
        ):
            output = io.StringIO()
            call_command(
                "run_bce_pilot",
                "--archive",
                str(self.archive_path),
                "--enterprise-number",
                self.enterprise_number,
                "--dry-run",
                stdout=output,
            )

        result = output.getvalue()
        self.assertIn("selected: 1", result)
        self.assertIn("SIMULATED pipeline results", result)
        self.assertIn("'pages_fetched': 1", result)
        self.assertIn("'candidates_skipped_no_opportunity': 3", result)
        self.assertIn("no external HTTP was made", result)
        self.assertFalse(
            Company.objects.filter(enterprise_number=self.enterprise_number).exists()
        )
        self.assertFalse(
            AgentRun.objects.filter(workflow_type="bce_website_pilot").exists()
        )
        self.assertFalse(
            AgentRun.objects.filter(workflow_type="bce_csv_import").exists()
        )
        self.assertFalse(DiscoveryCandidate.objects.exists())

    def test_execute_requires_explicit_http_authorization(self):
        with self.assertRaisesRegex(CommandError, "--authorize-http"):
            call_command(
                "run_bce_pilot",
                "--archive",
                str(self.archive_path),
                "--enterprise-number",
                self.enterprise_number,
                "--execute",
            )
        self.assertFalse(
            Company.objects.filter(enterprise_number=self.enterprise_number).exists()
        )
        self.assertFalse(
            AgentRun.objects.filter(workflow_type="bce_csv_import").exists()
        )
        self.assertFalse(DiscoveryCandidate.objects.exists())

    def test_blocked_preflight_rolls_back_import_without_live_http(self):
        with (
            patch(
                "apps.discovery.pilot_preflight.run_retention_purge",
                return_value=SimpleNamespace(status="succeeded"),
            ),
            patch.object(
                SafeWebsiteHttpClient,
                "get",
                side_effect=AssertionError("Blocked preflight attempted live HTTP"),
            ),
        ):
            output = io.StringIO()
            with self.assertRaisesRegex(CommandError, "preflight is blocked"):
                call_command(
                    "run_bce_pilot",
                    "--archive",
                    str(self.archive_path),
                    "--enterprise-number",
                    self.enterprise_number,
                    "--execute",
                    "--authorize-http",
                    stdout=output,
                )

        self.assertIn("Real website preflight: BLOCKED", output.getvalue())
        self.assertFalse(
            Company.objects.filter(enterprise_number=self.enterprise_number).exists()
        )
        self.assertFalse(
            AgentRun.objects.filter(workflow_type="bce_website_pilot").exists()
        )
