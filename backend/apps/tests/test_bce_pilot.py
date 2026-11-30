import io
import tempfile
import unittest
from datetime import timedelta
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
    BCE_PILOT_POSTAL_CODE_REGIONS,
    BcePilotDryRunWebsiteClient,
    bce_pilot_query_plan,
)
from apps.discovery.bce_selection import select_bce_numbers
from apps.discovery.management.commands.run_bce_pilot import (
    _has_target_nace_activity,
    _matches_s2p13_segment,
)
from apps.discovery.models import DiscoveryCandidate, SourceRetentionPolicy
from apps.discovery.providers import BceWebsiteProvider, WebSearchProviderError
from apps.discovery.safe_http import (
    HttpPageResponse,
    SafeWebsiteHttpClient,
    WebsiteFetchError,
)
from apps.discovery.schemas import (
    CandidateCompany,
    DiscoveryLanguage,
    DiscoveryRegion,
    SearchQuery,
    SourceProvenance,
)
from apps.discovery.website_enrichment import DiscoveredPageEnrichment
from apps.signals.models import CompanySignal


def _bce_number(first_eight: int) -> str:
    first = f"{first_eight:08d}"
    return f"{first}{97 - first_eight % 97:02d}"


def _write_archive(path: Path, enterprise_number: str, nace_code="47110") -> None:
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
            f"{enterprise_number},001,2025,{nace_code},MAIN\n"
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
    def test_s2p13_segments_use_main_nace_prefixes(self):
        self.assertTrue(_matches_s2p13_segment(["47.762"], "retail"))
        self.assertTrue(_matches_s2p13_segment(["46.341"], "wholesale"))
        self.assertTrue(_matches_s2p13_segment(["16.230"], "industry"))
        self.assertTrue(_matches_s2p13_segment(["49.410"], "industry"))
        self.assertFalse(_matches_s2p13_segment(["47.762"], "wholesale"))
        self.assertFalse(_matches_s2p13_segment(["49.310"], "industry"))

    def test_selection_rejects_invalid_scope_before_reading_archive(self):
        with self.assertRaises(ValueError):
            select_bce_numbers("missing.zip", quotas={"retail": 101}, regions=[])

    def test_s2p09_sector_filter_uses_adapter_nace_codes(self):
        self.assertTrue(_has_target_nace_activity(["47.762"]))
        self.assertTrue(_has_target_nace_activity(["16.230"]))
        self.assertTrue(_has_target_nace_activity(["49.410"]))
        self.assertFalse(_has_target_nace_activity(["58.110"]))
        self.assertFalse(_has_target_nace_activity(["52.210"]))

    def test_builtin_postal_code_regions_cover_wallonia_and_brussels(self):
        self.assertEqual(
            BCE_PILOT_POSTAL_CODE_REGIONS["1000"],
            DiscoveryRegion.BRUSSELS,
        )
        self.assertEqual(
            BCE_PILOT_POSTAL_CODE_REGIONS["1210"],
            DiscoveryRegion.BRUSSELS,
        )
        self.assertEqual(
            BCE_PILOT_POSTAL_CODE_REGIONS["1400"],
            DiscoveryRegion.WALLONIA,
        )
        self.assertEqual(
            BCE_PILOT_POSTAL_CODE_REGIONS["4000"],
            DiscoveryRegion.WALLONIA,
        )
        self.assertNotIn("3000", BCE_PILOT_POSTAL_CODE_REGIONS)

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
    def test_all_sectors_selection_includes_services(self):
        number = _bce_number(12345678)
        with tempfile.TemporaryDirectory() as directory:
            archive = Path(directory) / "bce.zip"
            _write_archive(archive, number, nace_code="62010")
            self.assertEqual(
                select_bce_numbers(
                    archive,
                    quotas={"all": 1},
                    regions=[DiscoveryRegion.BRUSSELS],
                ),
                {"all": [number]},
            )
            with self.assertRaises(ValueError):
                select_bce_numbers(
                    archive,
                    quotas={"industry": 1},
                    regions=[DiscoveryRegion.BRUSSELS],
                )

    def test_selection_excludes_existing_companies_and_respects_segment_and_region(
        self,
    ):
        number = _bce_number(12345678)
        with tempfile.TemporaryDirectory() as directory:
            archive = Path(directory) / "bce.zip"
            _write_archive(archive, number)
            self.assertEqual(
                select_bce_numbers(
                    archive,
                    quotas={"retail": 1},
                    regions=[DiscoveryRegion.BRUSSELS],
                ),
                {"retail": [number]},
            )
            for quotas, regions in [
                ({"wholesale": 1}, [DiscoveryRegion.BRUSSELS]),
                ({"retail": 1}, [DiscoveryRegion.WALLONIA]),
            ]:
                with self.assertRaises(ValueError):
                    select_bce_numbers(archive, quotas=quotas, regions=regions)
            Company.objects.create(name="Already known", enterprise_number=number)
            with self.assertRaises(ValueError):
                select_bce_numbers(
                    archive,
                    quotas={"retail": 1},
                    regions=[DiscoveryRegion.BRUSSELS],
                )

    def test_selection_excludes_a_previously_known_domain(self):
        number = _bce_number(12345678)
        with tempfile.TemporaryDirectory() as directory:
            archive = Path(directory) / "bce.zip"
            _write_archive(archive, number)
            Company.objects.create(name="Known", domain="WWW.SYNTHETIC-ENTERPRISE.TEST")
            with self.assertRaises(ValueError):
                select_bce_numbers(
                    archive,
                    quotas={"retail": 1},
                    regions=[DiscoveryRegion.BRUSSELS],
                )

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

    def test_local_prototype_uses_bounded_page_without_claiming_external_approval(self):
        approver = get_user_model().objects.get(username="bce-pilot-retention-approver")
        SourceRetentionPolicy.objects.create(
            source_key="website",
            approved=True,
            approval_reference="test-only",
            approved_at=timezone.now(),
            approved_by=approver,
            source_records_retention_days=365,
            page_content_retention_days=1,
            facts_retention_days=365,
            signals_retention_days=180,
            signal_evidence_retention_days=365,
            technical_metadata_retention_days=30,
            audit_metadata_retention_days=30,
        )

        def fake_get(client, url, *, authorize_url=None, request_budget_callback=None):
            if request_budget_callback is not None:
                request_budget_callback()
            client.requests_made += 1
            if url.endswith("/robots.txt"):
                return HttpPageResponse(
                    url=url,
                    status_code=404,
                    headers={"content-type": "text/plain"},
                    body=b"",
                )
            if authorize_url is not None and not authorize_url(url):
                raise AssertionError("The robots policy did not authorize the page.")
            body = (
                b"<html><head><title>Synthetic Enterprise</title>"
                b'<meta property="og:site_name" content="Synthetic Enterprise">'
                b"</head><body><main><p>We are opening a new store next month "
                b"in Brussels.</p></main></body></html>"
            )
            return HttpPageResponse(
                url=url,
                status_code=200,
                headers={"content-type": "text/html; charset=utf-8"},
                body=body,
            )

        with override_settings(
            DEBUG=True,
            BCE_OPEN_DATA_REUSE_APPROVED=False,
            BCE_OPEN_DATA_REUSE_APPROVAL_REFERENCE="",
            WEBSITE_TERMS_APPROVAL_REFERENCES={},
            WEBSITE_AUTO_DOMAIN_ADMISSION_POLICY_REFERENCE=(
                "HIVELAB-WEB-ACCESS-POLICY-001"
            ),
        ):
            with (
                patch(
                    "apps.discovery.pilot_preflight.run_retention_purge",
                    return_value=SimpleNamespace(status="succeeded"),
                ),
                patch.object(
                    SafeWebsiteHttpClient,
                    "get",
                    autospec=True,
                    side_effect=fake_get,
                ) as fake_http,
            ):
                output = io.StringIO()
                call_command(
                    "run_bce_pilot",
                    "--archive",
                    str(self.archive_path),
                    "--enterprise-number",
                    self.enterprise_number,
                    "--execute",
                    "--authorize-http",
                    "--local-prototype",
                    stdout=output,
                )

            result = output.getvalue()
            self.assertIn("SKIP: BCE Open Data license acceptance", result)
            self.assertIn("SKIP: External terms references", result)
            self.assertIn("LOCAL PROTOTYPE - ORIGINAL PAGES", result)
            self.assertIn("Prototype qualification score: 60/100", result)
            self.assertIn(
                "no BCE licence acceptance or external terms approval", result
            )
            self.assertEqual(fake_http.call_count, 2)

        candidate = DiscoveryCandidate.objects.get()
        self.assertIsNotNone(candidate.matched_company_id)
        self.assertEqual(
            candidate.matched_company.enterprise_number,
            self.enterprise_number,
        )
        self.assertEqual(candidate.provenance_metadata["qualification_score"], 60)
        signal = CompanySignal.objects.get()
        self.assertEqual(
            signal.verification_status,
            CompanySignal.VerificationStatus.UNVERIFIED,
        )
        self.assertEqual(
            signal.retention_expires_at,
            candidate.discovered_at + timedelta(days=180),
        )
        self.assertFalse(
            AgentRun.objects.get(workflow_type="bce_website_pilot").input_data[
                "bce_license_approved"
            ]
        )
        self.assertEqual(
            AgentRun.objects.get(workflow_type="bce_website_pilot").result_data[
                "stats"
            ]["signals_created"],
            1,
        )

    def test_local_prototype_is_rejected_outside_debug_mode(self):
        with override_settings(DEBUG=False):
            with self.assertRaisesRegex(CommandError, "only in DEBUG mode"):
                call_command(
                    "run_bce_pilot",
                    "--archive",
                    str(self.archive_path),
                    "--enterprise-number",
                    self.enterprise_number,
                    "--execute",
                    "--authorize-http",
                    "--local-prototype",
                )
