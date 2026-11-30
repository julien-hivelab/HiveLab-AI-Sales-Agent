from datetime import UTC, datetime

from django.contrib import admin
from django.core.management import call_command
from django.db import IntegrityError, transaction
from django.test import TransactionTestCase, override_settings

from apps.audit.models import AgentRun
from apps.audit.orchestration import new_run_state
from apps.campaigns.models import Campaign
from apps.companies.models import Company
from apps.discovery.discovery_pipeline import DiscoveryPipelineService
from apps.discovery.models import (
    DataSource,
    DiscoveryCandidate,
    SourceRecord,
    WebsitePilotBudget,
)
from apps.discovery.opportunities import assess_commercial_potential
from apps.discovery.pilot_limits import (
    PilotLimitReached,
    reserve_enrichment_http_request,
    reserve_enrichment_page,
)
from apps.discovery.retention import SourceRetentionError
from apps.discovery.safe_http import HttpPageResponse
from apps.discovery.schemas import (
    CandidateCompany,
    DiscoveryLanguage,
    DiscoveryRegion,
    ProviderPage,
    SearchOrigin,
    SearchQuery,
    SearchResult,
    SourceProvenance,
)
from apps.discovery.website_enrichment import SimulatedDiscoveredWebsiteClient
from apps.signals.models import CompanySignal


def _run() -> AgentRun:
    return AgentRun.objects.create(
        workflow_type="discovery_orchestration",
        status=AgentRun.Status.RUNNING,
        input_data={},
        result_data=new_run_state(["discovery", "web_search"]),
    )


def _query(campaign: str, suffix: str) -> SearchQuery:
    return SearchQuery(
        campaign=campaign,
        region=DiscoveryRegion.WALLONIA,
        language=DiscoveryLanguage.FRENCH,
        query=f"{campaign} {suffix}",
    )


def _result(url: str, campaign: str, number: int) -> SearchResult:
    retrieved_at = datetime(2026, 3, 10, tzinfo=UTC)
    origin = SearchOrigin(
        campaign=campaign,
        region=DiscoveryRegion.WALLONIA,
        language=DiscoveryLanguage.FRENCH,
        query=f"{campaign} first",
    )
    return SearchResult(
        title=f"SEARCH-ONLY title {number}",
        url=url,
        excerpt=f"SEARCH-ONLY excerpt {number}; never persist this text",
        relevance_score=0.9,
        origins=[origin],
        provenance=SourceProvenance(
            source_key="simulated",
            external_id=f"engine-{number}",
            url=url,
            title=f"SEARCH-ONLY title {number}",
            retrieved_at=retrieved_at,
            excerpt=f"SEARCH-ONLY excerpt {number}",
        ),
    )


class FixtureSearchProvider:
    provider_name = "simulated"

    def __init__(self, results_by_query: dict[str, list[SearchResult]]) -> None:
        self.results_by_query = results_by_query
        self.calls = 0

    def search(self, queries, *, limit, cursor=None):
        self.calls += 1
        items = self.results_by_query.get(queries[0].query, [])
        return ProviderPage[SearchResult](items=items[:limit])


class FixtureWebsiteClient(SimulatedDiscoveredWebsiteClient):
    def __init__(self, pages: dict[str, str]) -> None:
        super().__init__()
        self.pages = pages

    def get(self, url, *, authorize_url=None):
        self.requests_made += 1
        if url.endswith("/robots.txt"):
            return HttpPageResponse(
                url=url,
                status_code=404,
                headers={"content-type": "text/plain"},
                body=b"",
            )
        if authorize_url is not None and not authorize_url(url):
            raise RuntimeError("fixture URL was disallowed by robots policy")
        body = self.pages.get(url)
        if body is None:
            return HttpPageResponse(
                url=url,
                status_code=404,
                headers={"content-type": "text/html"},
                body=b"",
            )
        return HttpPageResponse(
            url=url,
            status_code=200,
            headers={"content-type": "text/html; charset=utf-8"},
            body=body.encode(),
        )


def _html(site_name: str, body: str) -> str:
    return (
        "<!doctype html><html><head>"
        f"<title>{site_name} | News</title>"
        f'<meta property="og:site_name" content="{site_name}">'
        '<meta property="article:published_time" content="2026-03-08">'
        "</head><body>"
        f"{body}"
        "</body></html>"
    )


def _setup_campaigns():
    call_command("seed_campaigns", verbosity=0)


class DiscoveryPipelineTests(TransactionTestCase):
    def test_passenger_transport_is_not_misclassified_as_target_logistics(self):
        passenger_transport = assess_commercial_potential(["49.310"], ())
        parking = assess_commercial_potential(["52.210"], ())
        freight_logistics = assess_commercial_potential(["52.100"], ())

        self.assertEqual(passenger_transport.campaign_scores["industry"], 0)
        self.assertEqual(passenger_transport.score, 0)
        self.assertEqual(parking.campaign_scores["industry"], 0)
        self.assertEqual(freight_logistics.campaign_scores["industry"], 65)

    def test_pipeline_uses_original_pages_and_creates_reviewable_candidates(self):
        _setup_campaigns()
        run = _run()
        retailer = Company.objects.create(
            name="Retail Demo",
            enterprise_number="0123456749",
            domain="retailer.example.test",
            region="wallonia",
        )
        odoo_buyer = Company.objects.create(
            name="Odoo Buyer",
            domain="odoo-buyer.example.test",
            region="wallonia",
        )

        urls = {
            "retail": (
                "https://retailer.example.test/news/opening",
                "https://retailer.example.test/news/opening-duplicate",
                "https://fr-retailer.example.test/news/opening",
                "https://inaccessible.example.test/news",
            ),
            "odoo": (
                "https://odoo-buyer.example.test/careers",
                "https://odoo-integrator.example.test/services",
            ),
            "industry": (
                "https://industry.example.test/news/traceability",
                "https://article.example.test/rfid",
                "https://no-page.example.test/news",
            ),
        }
        results_by_query = {
            "odoo first": [
                _result(urls["odoo"][0], "odoo", 1),
                _result(urls["odoo"][1], "odoo", 2),
            ],
            "retail first": [
                _result(urls["retail"][0], "retail", 3),
                _result(urls["retail"][1], "retail", 4),
                _result(urls["retail"][2], "retail", 5),
                _result(urls["retail"][3], "retail", 6),
            ],
            "industry first": [
                _result(urls["industry"][0], "industry", 7),
                _result(urls["industry"][1], "industry", 8),
                _result(urls["industry"][2], "industry", 9),
            ],
        }
        provider = FixtureSearchProvider(results_by_query)
        website_client = FixtureWebsiteClient(
            {
                urls["retail"][0]: _html(
                    "Retail Demo",
                    "<p>BCE 0123.456.749</p>"
                    "<p>We are opening a new store next month in Wallonia.</p>",
                ),
                urls["retail"][1]: _html(
                    "Retail Demo",
                    "<p>BCE 0123.456.749</p>"
                    "<p>We are opening a new store next month in Wallonia.</p>",
                ),
                urls["retail"][2]: _html(
                    "French Retail",
                    "<p>We are opening a new store next month in Paris, France.</p>",
                ),
                urls["odoo"][0]: _html(
                    "Odoo Buyer",
                    "<p>We are hiring an Odoo developer in Wallonia.</p>",
                ),
                urls["odoo"][1]: _html(
                    "Odoo Integrator",
                    "<p>We are an Odoo integration partner in Brussels.</p>",
                ),
                urls["industry"][0]: _html(
                    "North Industry",
                    "<p>We are implementing a traceability project in our "
                    "warehouse in Brussels.</p>",
                ),
                urls["industry"][1]: _html(
                    "",
                    "<title>Article about RFID</title>"
                    "<p>An overview of RFID technology in Brussels.</p>",
                ),
            }
        )
        plan = [
            _query("odoo", "first"),
            _query("odoo", "second"),
            _query("retail", "first"),
            _query("retail", "second"),
            _query("industry", "first"),
            _query("industry", "second"),
        ]
        report = DiscoveryPipelineService().run(
            agent_run=run,
            campaigns=["odoo", "retail", "industry"],
            regions=[DiscoveryRegion.WALLONIA, DiscoveryRegion.BRUSSELS],
            provider=provider,
            website_client=website_client,
            simulation=True,
            query_plan=plan,
        )

        self.assertEqual(provider.calls, 6)
        self.assertEqual(report.stats["search_requests"], 6)
        self.assertEqual(report.stats["raw_results"], 9)
        self.assertTrue(report.stats["pagination_disabled"])
        self.assertEqual(
            report.stats["candidates_created"],
            3,
            (
                report.stats,
                list(
                    DiscoveryCandidate.objects.values(
                        "campaign__segment",
                        "opportunity_type",
                        "source_url",
                        "proposed_enterprise_number",
                    )
                ),
            ),
        )
        self.assertEqual(
            report.stats["candidate_duplicates"],
            1,
            (
                report.stats,
                list(
                    DiscoveryCandidate.objects.values(
                        "campaign__segment",
                        "opportunity_type",
                        "source_url",
                        "proposed_enterprise_number",
                        "fingerprint",
                    )
                ),
            ),
        )
        self.assertEqual(report.stats["competitors_excluded"], 1)
        self.assertGreaterEqual(report.stats["candidates_skipped_no_identity"], 2)
        self.assertEqual(DiscoveryCandidate.objects.count(), 3)
        self.assertEqual(SourceRecord.objects.count(), 3)
        self.assertEqual(Company.objects.count(), 2)
        self.assertEqual(CompanySignal.objects.count(), 0)
        self.assertIsNotNone(admin.site._registry.get(DiscoveryCandidate))

        candidates = list(
            DiscoveryCandidate.objects.select_related(
                "source_record", "matched_company"
            )
        )
        self.assertTrue(all(candidate.source_record_id for candidate in candidates))
        self.assertTrue(all(candidate.excerpt == "" for candidate in candidates))
        self.assertTrue(all(candidate.query == "" for candidate in candidates))
        self.assertFalse(
            any(
                "SEARCH-ONLY" in candidate.title
                or "SEARCH-ONLY" in candidate.observed_fact
                or "SEARCH-ONLY" in str(candidate.provenance_metadata)
                for candidate in candidates
            )
        )
        self.assertFalse(
            SourceRecord.objects.filter(title__contains="SEARCH-ONLY").exists()
        )
        self.assertTrue(
            any(
                candidate.matched_company_id == retailer.pk
                and candidate.proposed_enterprise_number == "0123456749"
                and candidate.opportunity_type == "retail_store_opening"
                for candidate in candidates
            )
        )
        self.assertTrue(
            any(
                candidate.matched_company_id == odoo_buyer.pk
                and candidate.opportunity_type == "odoo_hiring"
                for candidate in candidates
            )
        )
        industry = next(
            c for c in candidates if c.opportunity_type == "industry_traceability"
        )
        self.assertEqual(industry.proposed_name, "North Industry")
        self.assertEqual(industry.region, DiscoveryRegion.BRUSSELS.value)
        self.assertEqual(industry.source_url, urls["industry"][0])
        self.assertEqual(industry.source_record.url, industry.source_url)
        self.assertIsNotNone(industry.published_at)
        self.assertEqual(industry.provenance_metadata["source"], "original_website")
        self.assertTrue(industry.observed_fact.startswith("We are implementing"))
        self.assertTrue(industry.commercial_hypothesis)

    def test_pipeline_blocks_without_website_retention_before_search(self):
        _setup_campaigns()
        run = _run()
        provider = FixtureSearchProvider({})
        query = _query("retail", "first")
        with override_settings(
            DISCOVERY_ORIGINAL_PAGE_FETCH_ENABLED=True,
            WEBSITE_ENRICHMENT_ALLOWED_DOMAINS=("retailer.example.test",),
            WEBSITE_TERMS_APPROVAL_REFERENCES={
                "retailer.example.test": "approved terms fixture"
            },
        ):
            with self.assertRaisesRegex(
                SourceRetentionError,
                "No approved retention policy",
            ):
                DiscoveryPipelineService().run(
                    agent_run=run,
                    campaigns=["retail"],
                    regions=[DiscoveryRegion.WALLONIA],
                    provider=provider,
                    simulation=False,
                    query_plan=[query],
                )
        self.assertEqual(provider.calls, 0)
        self.assertEqual(DiscoveryCandidate.objects.count(), 0)
        self.assertEqual(SourceRecord.objects.count(), 0)

    def test_pipeline_crawls_three_prioritized_pages_and_explains_potential(self):
        _setup_campaigns()
        run = _run()
        Company.objects.create(
            name="Retail Demo",
            enterprise_number="0123456749",
            domain="retailer.example.test",
            website="https://retailer.example.test/",
            region="wallonia",
            nace_codes=["47.710"],
        )
        query = _query("retail", "first")
        homepage = "https://retailer.example.test/"
        products = "https://retailer.example.test/services"
        news = "https://retailer.example.test/news/opening"
        more = "https://retailer.example.test/about"
        provider = FixtureSearchProvider(
            {query.query: [_result(homepage, "retail", 60)]}
        )
        website_client = FixtureWebsiteClient(
            {
                homepage: _html(
                    "Retail Demo",
                    '<a href="/news/opening">News</a><a href="/services">Services</a>',
                ),
                products: _html(
                    "Retail Demo",
                    "<p>We manage POS and inventory for multiple stores "
                    "in Wallonia.</p>"
                    '<a href="/about">About</a>',
                ),
                news: _html(
                    "Retail Demo",
                    "<p>We are opening a new store next month in Wallonia.</p>",
                ),
                more: _html("Retail Demo", "<p>About our company.</p>"),
            }
        )

        with override_settings(WEBSITE_RECURSIVE_CRAWL_ENABLED=True):
            report = DiscoveryPipelineService().run(
                agent_run=run,
                campaigns=["retail"],
                regions=[DiscoveryRegion.WALLONIA],
                provider=provider,
                website_client=website_client,
                simulation=True,
                query_plan=[query],
                selected_companies=[
                    CandidateCompany(
                        external_id="bce:0123456749",
                        name="Retail Demo",
                        enterprise_number="0123456749",
                        domain="retailer.example.test",
                        website=homepage,
                        region=DiscoveryRegion.WALLONIA,
                        active=True,
                        nace_codes=["47.710"],
                        provenance=SourceProvenance(
                            source_key="bce-csv",
                            external_id="bce:0123456749",
                            url=homepage,
                            retrieved_at=datetime(2026, 3, 10, tzinfo=UTC),
                        ),
                    )
                ],
            )

        self.assertEqual(report.stats["pages_attempted"], 3)
        self.assertEqual(report.stats["pages_fetched"], 3)
        self.assertEqual(report.stats["http_requests_consumed"], 4)
        diagnostic = report.company_diagnostics[0]
        self.assertEqual(diagnostic["enterprise_number"], "0123456749")
        self.assertEqual(diagnostic["pages_consulted"], 3)
        self.assertEqual(
            [page["url"] for page in diagnostic["pages"]],
            [homepage, products, news],
        )
        self.assertEqual(
            diagnostic["commercial_potential"]["score"],
            90,
        )
        self.assertFalse(
            diagnostic["commercial_potential"]["purchase_intent_confirmed"]
        )
        self.assertEqual(
            diagnostic["opportunity_signals"][0]["opportunity_type"],
            "retail_store_opening",
        )
        self.assertIn(
            {
                "url": "https://retailer.example.test/robots.txt",
                "http_status": 404,
                "redirects": 0,
            },
            diagnostic["pages"][0]["related_http_responses"],
        )
        self.assertNotIn("<html", str(diagnostic).casefold())

    def test_crawl_skips_redirect_destination_and_shopping_utility_pages(self):
        _setup_campaigns()
        run = _run()
        start = "https://www.retailer.example.test/"
        final = "https://retailer.example.test/"
        services = "https://retailer.example.test/services"
        news = "https://retailer.example.test/news"
        query = _query("retail", "first")
        provider = FixtureSearchProvider({query.query: [_result(start, "retail", 61)]})

        class RedirectingClient(FixtureWebsiteClient):
            def get(self, url, *, authorize_url=None):
                if url == start:
                    self.requests_made += 1
                    return HttpPageResponse(
                        url=final,
                        status_code=200,
                        headers={"content-type": "text/html"},
                        body=_html(
                            "Retail Demo",
                            '<a href="/">Home</a><a href="/shop/cart">Cart</a>'
                            '<a href="/shop/wishlist">Wishlist</a>'
                            '<a href="/wp-login.php">Login</a>'
                            '<a href="/mon-compte-2/">Account</a>'
                            '<a href="/files/technical.pdf">PDF</a>'
                            '<a href="/services">Services</a><a href="/news">News</a>',
                        ).encode(),
                        redirects=1,
                    )
                return super().get(url, authorize_url=authorize_url)

        client = RedirectingClient(
            {
                services: _html("Retail Demo", "<p>Services</p>"),
                news: _html("Retail Demo", "<p>News</p>"),
            }
        )
        with override_settings(WEBSITE_RECURSIVE_CRAWL_ENABLED=True):
            report = DiscoveryPipelineService().run(
                agent_run=run,
                campaigns=["retail"],
                regions=[DiscoveryRegion.WALLONIA],
                provider=provider,
                website_client=client,
                simulation=True,
                query_plan=[query],
            )
        pages = report.company_diagnostics[0]["pages"]
        self.assertEqual([page["url"] for page in pages], [start, services, news])

    def test_selected_bce_number_is_not_replaced_by_conflicting_page_number(self):
        _setup_campaigns()
        run = _run()
        homepage = "https://retailer.example.test/"
        Company.objects.create(
            name="Retail Demo",
            enterprise_number="0403962636",
            domain="retailer.example.test",
            region="wallonia",
        )
        selected = CandidateCompany(
            external_id="bce:0403962636",
            name="Retail Demo",
            enterprise_number="0403962636",
            domain="retailer.example.test",
            website=homepage,
            region=DiscoveryRegion.WALLONIA,
            active=True,
            nace_codes=["47710"],
            provenance=SourceProvenance(
                source_key="bce-csv",
                external_id="bce:0403962636",
                url=homepage,
                retrieved_at=datetime(2026, 3, 10, tzinfo=UTC),
            ),
        )
        query = _query("retail", "first")
        report = DiscoveryPipelineService().run(
            agent_run=run,
            campaigns=["retail"],
            regions=[DiscoveryRegion.WALLONIA],
            provider=FixtureSearchProvider(
                {query.query: [_result(homepage, "retail", 62)]}
            ),
            website_client=FixtureWebsiteClient(
                {homepage: _html("Retail Demo", "<p>BCE 0407.234.407</p>")}
            ),
            simulation=True,
            query_plan=[query],
            selected_companies=[selected],
        )
        diagnostic = report.company_diagnostics[0]
        identity = diagnostic["pages"][0]["identity"]
        self.assertEqual(diagnostic["enterprise_number"], "0403962636")
        self.assertEqual(identity["page_enterprise_number"], "0407234407")
        self.assertTrue(identity["bce_conflict"])
        self.assertEqual(identity["failure_reason"], "bce_identity_conflict")

    def test_s2p09_http_budget_is_isolated_and_stops_before_request_61(self):
        run = _run()
        with override_settings(
            DISCOVERY_PILOT_MAX_HTTP_REQUESTS=60,
            DISCOVERY_PILOT_MAX_COMPANIES=10,
            DISCOVERY_PILOT_MAX_ENRICHMENT_PAGES=30,
            DISCOVERY_PILOT_MAX_PAGES_PER_COMPANY=3,
        ):
            for _ in range(60):
                reserve_enrichment_http_request(
                    run,
                    global_pilot=True,
                    budget_key=WebsitePilotBudget.Key.S2_P09,
                )
            for _ in range(3):
                reserve_enrichment_page(
                    run,
                    company_key="bce:0123456749",
                    global_pilot=True,
                    budget_key=WebsitePilotBudget.Key.S2_P09,
                )
            with self.assertRaisesRegex(PilotLimitReached, "HTTP request limit"):
                reserve_enrichment_http_request(
                    run,
                    global_pilot=True,
                    budget_key=WebsitePilotBudget.Key.S2_P09,
                )
            with self.assertRaisesRegex(PilotLimitReached, "page limit reached"):
                reserve_enrichment_page(
                    run,
                    company_key="bce:0123456749",
                    global_pilot=True,
                    budget_key=WebsitePilotBudget.Key.S2_P09,
                )
            for index in range(2, 11):
                reserve_enrichment_page(
                    run,
                    company_key=f"bce:company-{index}",
                    global_pilot=True,
                    budget_key=WebsitePilotBudget.Key.S2_P09,
                )
            with self.assertRaisesRegex(PilotLimitReached, "company limit reached"):
                reserve_enrichment_page(
                    run,
                    company_key="bce:company-11",
                    global_pilot=True,
                    budget_key=WebsitePilotBudget.Key.S2_P09,
                )

        p09_budget = WebsitePilotBudget.objects.get(pk=WebsitePilotBudget.Key.S2_P09)
        self.assertEqual(p09_budget.http_requests_attempted, 60)
        self.assertEqual(p09_budget.companies_attempted, 10)
        self.assertEqual(p09_budget.pages_attempted, 12)
        self.assertFalse(
            WebsitePilotBudget.objects.filter(pk=WebsitePilotBudget.Key.S2_P06).exists()
        )

    def test_s2p12_budget_enforces_its_own_limits_across_runs(self):
        run = _run()
        with override_settings(
            DISCOVERY_PILOT_MAX_HTTP_REQUESTS=60,
            DISCOVERY_PILOT_MAX_COMPANIES=10,
            DISCOVERY_PILOT_MAX_ENRICHMENT_PAGES=30,
            DISCOVERY_PILOT_MAX_PAGES_PER_COMPANY=3,
        ):
            for index in range(5):
                for _ in range(3):
                    reserve_enrichment_page(
                        run,
                        company_key=f"bce:company-{index}",
                        global_pilot=True,
                        budget_key=WebsitePilotBudget.Key.S2_P12,
                    )
            with self.assertRaises(PilotLimitReached):
                reserve_enrichment_page(
                    _run(),
                    company_key="bce:company-6",
                    global_pilot=True,
                    budget_key=WebsitePilotBudget.Key.S2_P12,
                )
            for _ in range(30):
                reserve_enrichment_http_request(
                    run, global_pilot=True, budget_key=WebsitePilotBudget.Key.S2_P12
                )
            with self.assertRaises(PilotLimitReached):
                reserve_enrichment_http_request(
                    _run(), global_pilot=True, budget_key=WebsitePilotBudget.Key.S2_P12
                )
        self.assertFalse(
            WebsitePilotBudget.objects.filter(pk=WebsitePilotBudget.Key.S2_P09).exists()
        )

    def test_s2p13_has_three_isolated_sixty_request_budgets(self):
        run = _run()
        keys = (
            WebsitePilotBudget.Key.S2_P13_RETAIL,
            WebsitePilotBudget.Key.S2_P13_WHOLESALE,
            WebsitePilotBudget.Key.S2_P13_INDUSTRY,
        )
        with override_settings(DISCOVERY_PILOT_MAX_HTTP_REQUESTS=60):
            for key in keys:
                segment_run = _run()
                for _ in range(60):
                    reserve_enrichment_http_request(
                        segment_run, global_pilot=True, budget_key=key
                    )
                with self.assertRaises(PilotLimitReached):
                    reserve_enrichment_http_request(
                        run, global_pilot=True, budget_key=key
                    )
        self.assertEqual(
            sum(
                WebsitePilotBudget.objects.filter(pk__in=keys).values_list(
                    "http_requests_attempted", flat=True
                )
            ),
            180,
        )
        self.assertFalse(
            WebsitePilotBudget.objects.filter(pk=WebsitePilotBudget.Key.S2_P09).exists()
        )

    def test_s2p18_budget_limits_are_shared_across_runs(self):
        key = WebsitePilotBudget.Key.S2_P18
        budget = WebsitePilotBudget.objects.create(
            key=key,
            companies_attempted=99,
            pages_attempted=298,
            http_requests_attempted=599,
        )
        run = _run()
        reserve_enrichment_page(
            run, company_key="bce:last", global_pilot=True, budget_key=key
        )
        reserve_enrichment_page(
            run, company_key="bce:last", global_pilot=True, budget_key=key
        )
        reserve_enrichment_http_request(run, global_pilot=True, budget_key=key)
        with self.assertRaises(PilotLimitReached):
            reserve_enrichment_page(
                _run(), company_key="bce:too-many", global_pilot=True, budget_key=key
            )
        with self.assertRaises(PilotLimitReached):
            reserve_enrichment_http_request(_run(), global_pilot=True, budget_key=key)
        budget.refresh_from_db()
        self.assertEqual(
            (
                budget.companies_attempted,
                budget.pages_attempted,
                budget.http_requests_attempted,
            ),
            (100, 300, 600),
        )

    def test_s2p18_keeps_per_company_and_per_run_caps(self):
        key = WebsitePilotBudget.Key.S2_P18
        run = _run()
        with override_settings(
            DISCOVERY_PILOT_MAX_HTTP_REQUESTS=2,
            DISCOVERY_PILOT_MAX_PAGES_PER_COMPANY=3,
        ):
            for _ in range(3):
                reserve_enrichment_page(
                    run, company_key="bce:one", global_pilot=True, budget_key=key
                )
            with self.assertRaises(PilotLimitReached):
                reserve_enrichment_page(
                    _run(), company_key="bce:one", global_pilot=True, budget_key=key
                )
            for _ in range(2):
                reserve_enrichment_http_request(run, global_pilot=True, budget_key=key)
            with self.assertRaises(PilotLimitReached):
                reserve_enrichment_http_request(run, global_pilot=True, budget_key=key)
            reserve_enrichment_http_request(_run(), global_pilot=True, budget_key=key)

    def test_pipeline_stops_at_fifteen_candidates(self):
        _setup_campaigns()
        run = _run()
        query = _query("retail", "first")
        results = []
        pages = {}
        for index in range(18):
            company_index = index // 3
            page_index = index % 3
            url = (
                f"https://retailer-{company_index}.example.test/"
                f"news/opening-{page_index}"
            )
            results.append(_result(url, "retail", index + 20))
            pages[url] = _html(
                f"Retail Buyer {company_index}",
                (
                    "<p>We are opening a new store "
                    f"number {index} next month in Wallonia.</p>"
                ),
            )
        provider = FixtureSearchProvider({query.query: results})
        website_client = FixtureWebsiteClient(pages)

        report = DiscoveryPipelineService().run(
            agent_run=run,
            campaigns=["retail"],
            regions=[DiscoveryRegion.WALLONIA],
            provider=provider,
            website_client=website_client,
            simulation=True,
            query_plan=[query],
        )

        self.assertEqual(provider.calls, 1)
        self.assertEqual(report.stats["raw_results"], 18)
        self.assertEqual(report.stats["candidates_created"], 15)
        self.assertEqual(report.stats["candidate_limit_reached"], 1)
        self.assertEqual(DiscoveryCandidate.objects.count(), 15)

    def test_original_page_persistence_requires_original_source_fields(self):
        _setup_campaigns()
        campaign = Campaign.objects.get(segment="retail")
        source = DataSource.objects.create(
            name="Fixture website",
            source_type="website",
        )
        source_record = SourceRecord.objects.create(
            source=source,
            external_id="fixture-page",
            url="https://retailer.example.test/news/opening",
            title="Retail Demo",
            retrieved_at=datetime(2026, 3, 10, tzinfo=UTC),
        )
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                DiscoveryCandidate.objects.create(
                    campaign=campaign,
                    source_key="simulated-web-search",
                    source_url="https://retailer.example.test/news/opening",
                    title="Search-only result",
                    query="retail",
                    discovered_at=datetime(2026, 3, 10, tzinfo=UTC),
                    fingerprint="invalid-source-candidate",
                    source_record=source_record,
                    opportunity_type="retail_store_opening",
                    observed_fact="A store opening was announced.",
                )
