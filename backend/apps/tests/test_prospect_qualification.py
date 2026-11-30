import unittest
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import TransactionTestCase, override_settings
from django.utils import timezone

from apps.audit.models import AgentRun
from apps.campaigns.models import Campaign
from apps.companies.models import Company
from apps.discovery.models import (
    DiscoveryCandidate,
    DiscoveryPilotUsage,
    SourceRetentionPolicy,
    WebsitePilotBudget,
)
from apps.discovery.prospect_qualification import (
    assess_prospect,
    reassess_completed_run,
)
from apps.discovery.prospect_reassessment import (
    assess_requalification,
    reassess_separately,
)
from apps.discovery.website_enrichment import EnrichmentFact
from apps.signals.models import CompanySignal


class ProspectAssessmentTests(unittest.TestCase):
    def test_nace_only_fit_does_not_create_qualification_or_fake_intent(self):
        assessment = assess_prospect(
            nace_codes=["46.190"],
            facts=(),
            page_statuses=(200,),
            opportunity_signals=(),
            threshold=60,
        )

        self.assertEqual(assessment.fit_score, 60)
        self.assertEqual(assessment.qualification_status, "insufficient_evidence")
        self.assertFalse(assessment.independent_evidence)
        self.assertIsNone(assessment.intent_score)
        self.assertEqual(assessment.intent_status, "not_observed")

    def test_relevant_site_fact_qualifies_fit_without_purchase_intent(self):
        fact = EnrichmentFact(
            company_id="0123456749",
            category="company_name",
            value="Serneels - Jeux & Jouets",
            source_url="https://serneels.example/",
            excerpt="Serneels - Jeux & Jouets",
        )

        assessment = assess_prospect(
            nace_codes=["47640"],
            facts=(fact,),
            page_statuses=(200,),
            opportunity_signals=(),
            threshold=60,
        )

        self.assertEqual(assessment.fit_score, 65)
        self.assertEqual(assessment.best_campaign, "retail")
        self.assertEqual(assessment.qualification_status, "qualified_fit")
        self.assertIsNone(assessment.intent_score)
        self.assertEqual(assessment.intent_status, "not_observed")
        self.assertEqual(assessment.evidence[0]["source_url"], fact.source_url)
        self.assertEqual(assessment.observed_facts[0]["source_url"], fact.source_url)
        self.assertIn("guardrails", assessment.llm_review_context)
        self.assertIn(
            "questions_to_ask",
            assessment.llm_review_context["response_schema"],
        )

    def test_repeated_company_name_does_not_inflate_confidence(self):
        facts = (
            EnrichmentFact(
                company_id="0478244840",
                category="company_name",
                value="Atmosphere & Bois",
                source_url="https://wood.example/",
                excerpt="Atmosphere & Bois",
            ),
            EnrichmentFact(
                company_id="0478244840",
                category="company_name",
                value="A propos - Atmosphere & Bois",
                source_url="https://wood.example/about/",
                excerpt="A propos - Atmosphere & Bois",
            ),
        )

        assessment = assess_prospect(
            nace_codes=["16230", "46130"],
            facts=facts,
            page_statuses=(200, 200),
            opportunity_signals=(),
        )

        self.assertEqual(assessment.qualification_status, "qualified_fit")
        self.assertEqual(assessment.confidence, "medium")

    def test_opportunity_score_is_separate_and_threshold_is_configurable(self):
        fact = EnrichmentFact(
            company_id="0123456749",
            category="product_service",
            value="Toys",
            source_url="https://serneels.example/products/",
            excerpt="Jeux & Jouets",
        )
        signal = {
            "status": "created",
            "opportunity_type": "retail_store_opening",
            "expressed_need": False,
        }

        assessment = assess_prospect(
            nace_codes=["47640"],
            facts=(fact,),
            page_statuses=(200,),
            opportunity_signals=(signal,),
            threshold=70,
        )

        self.assertEqual(assessment.fit_score, 65)
        self.assertEqual(assessment.intent_score, 70)
        self.assertEqual(assessment.intent_status, "observed")
        self.assertEqual(
            assessment.qualification_status,
            "insufficient_evidence",
        )

    def test_verified_opportunity_is_qualified_separately_from_fit(self):
        assessment = assess_prospect(
            nace_codes=["47640"],
            facts=(
                EnrichmentFact(
                    company_id="0123456749",
                    category="company_name",
                    value="Serneels - Jeux & Jouets",
                    source_url="https://serneels.example/",
                    excerpt="Serneels - Jeux & Jouets",
                ),
            ),
            page_statuses=(200,),
            opportunity_signals=(
                {
                    "status": "created",
                    "opportunity_type": "retail_store_opening",
                    "observed_fact": "The company announced a new store.",
                    "source_url": "https://serneels.example/news/",
                    "expressed_need": False,
                },
            ),
        )

        self.assertEqual(assessment.fit_score, 65)
        self.assertEqual(assessment.intent_score, 70)
        self.assertEqual(
            assessment.qualification_status,
            "qualified_opportunity",
        )

    def test_failed_pages_leave_intent_unknown(self):
        assessment = assess_prospect(
            nace_codes=["47791"],
            facts=(),
            page_statuses=("fetch_error",),
            opportunity_signals=(),
        )

        self.assertIsNone(assessment.intent_score)
        self.assertEqual(assessment.intent_status, "unknown")

    @override_settings(DISCOVERY_FIT_SCORE_THRESHOLD=70)
    def test_default_threshold_uses_the_configured_setting(self):
        assessment = assess_prospect(
            nace_codes=["47640"],
            facts=(
                EnrichmentFact(
                    company_id="0123456749",
                    category="company_name",
                    value="Serneels - Jeux & Jouets",
                    source_url="https://serneels.example/",
                    excerpt="Serneels - Jeux & Jouets",
                ),
            ),
            page_statuses=(200,),
            opportunity_signals=(),
        )

        self.assertEqual(assessment.fit_score, 65)
        self.assertEqual(assessment.qualification_status, "insufficient_evidence")


class PersistedRunReassessmentTests(TransactionTestCase):
    def test_new_reassessment_is_separate_idempotent_and_preserves_history(self):
        user = get_user_model().objects.create_user(username="requalification-reviewer")
        now = timezone.now()
        SourceRetentionPolicy.objects.create(
            source_key="website",
            approved=True,
            approval_reference="approved-policy",
            approved_at=now,
            approved_by=user,
            signals_retention_days=180,
        )
        company = Company.objects.create(
            name="Distributor",
            enterprise_number="0123456749",
            domain="distributor.example",
            region="wallonia",
            nace_codes=["46360"],
        )
        Campaign.objects.create(name="Odoo", segment=Campaign.Segment.ODOO)
        original_data = {
            "company_diagnostics": [
                {
                    "name": company.name,
                    "enterprise_number": company.enterprise_number,
                    "nace_codes": ["46360"],
                    "pages": [
                        {
                            "http_status": 200,
                            "facts_detected": [
                                {
                                    "category": "product_service",
                                    "excerpt": (
                                        "Nous assurons des livraisons "
                                        "rapides et fiables."
                                    ),
                                    "source_url": "https://distributor.example/",
                                }
                            ],
                        }
                    ],
                    "s2p10_qualification": {
                        "fit_score": 60,
                        "qualification_status": "insufficient_evidence",
                    },
                }
            ]
        }
        source = AgentRun.objects.create(
            workflow_type="bce_website_pilot",
            status=AgentRun.Status.COMPLETED,
            started_at=now - timedelta(days=1),
            input_data={"website_budget_key": WebsitePilotBudget.Key.S2_P13_WHOLESALE},
            result_data=original_data,
        )
        preview = reassess_separately(source, apply=False)
        self.assertEqual(preview["results"][0]["qualification_status"], "qualified_fit")
        self.assertEqual(DiscoveryCandidate.objects.count(), 0)
        first = reassess_separately(source, apply=True)
        second = reassess_separately(source, apply=True)
        self.assertEqual(first, second)
        self.assertEqual(len(first["candidates_created"]), 1)
        self.assertEqual(DiscoveryCandidate.objects.count(), 1)
        candidate = DiscoveryCandidate.objects.get()
        self.assertEqual(str(candidate.agent_run_id), second["reassessment_run_id"])
        self.assertEqual(candidate.discovered_at, source.started_at)
        self.assertEqual(candidate.provenance_metadata["source_run_id"], str(source.pk))
        source.refresh_from_db()
        self.assertEqual(source.result_data, original_data)
        budget = WebsitePilotBudget.objects.get(
            key=WebsitePilotBudget.Key.S2_P13_WHOLESALE
        )
        self.assertEqual(budget.candidates_retained, 1)
        self.assertEqual(budget.http_requests_attempted, 0)

    def test_digital_storage_does_not_count_as_operational_corroboration(self):
        diagnostic = {
            "enterprise_number": "0123456749",
            "nace_codes": ["11050"],
            "pages": [
                {
                    "http_status": 200,
                    "facts_detected": [
                        {
                            "category": "operations",
                            "excerpt": (
                                "Le stockage ou l'accès technique est utilisé "
                                "à des fins statistiques."
                            ),
                            "source_url": "https://example.test/",
                        }
                    ],
                }
            ],
        }
        assessment, _, _, _, components = assess_requalification(diagnostic, 60)
        self.assertEqual(components["observed_operations"], 0)
        self.assertFalse(assessment.independent_evidence)
        self.assertEqual(assessment.qualification_status, "insufficient_evidence")

    def test_generic_negative_and_historical_mentions_are_not_corroboration(self):
        company = Company.objects.create(
            name="Retail", enterprise_number="0123456749", region="brussels"
        )
        for excerpt, url in (
            ("Livraison gratuite", "https://example.test/"),
            ("En rupture de stock", "https://example.test/"),
            ("We do not offer delivery services.", "https://example.test/"),
            (
                "La production atteint 30.000 hl.",
                "https://example.test/notre-histoire/",
            ),
            (
                "In my view, for a product to be visually appealing.",
                "https://example.test/",
            ),
        ):
            diagnostic = {
                "enterprise_number": company.enterprise_number,
                "nace_codes": ["47716"],
                "pages": [
                    {
                        "http_status": 200,
                        "facts_detected": [
                            {
                                "category": "operations",
                                "excerpt": excerpt,
                                "source_url": url,
                            }
                        ],
                    }
                ],
            }
            with self.subTest(excerpt=excerpt):
                assessment, _, _, _, _ = assess_requalification(diagnostic, 60)
                self.assertEqual(
                    assessment.qualification_status, "insufficient_evidence"
                )

    def test_requalification_uses_specific_stock_and_product_evidence(self):
        Company.objects.create(
            name="Retail",
            enterprise_number="0123456749",
            region="brussels",
        )
        diagnostic = {
            "enterprise_number": "0123456749",
            "nace_codes": ["47716"],
            "pages": [
                {
                    "http_status": 200,
                    "facts_detected": [
                        {
                            "category": "operations",
                            "excerpt": (
                                "Stock changes during the day — call us to hold a size."
                            ),
                            "source_url": "https://example.test/products/",
                        }
                    ],
                }
            ],
        }
        assessment, _, _, _, _ = assess_requalification(diagnostic, 60)
        self.assertEqual(assessment.qualification_status, "qualified_fit")
        diagnostic["pages"][0]["identity"] = {"status": "ambiguous"}
        assessment, _, _, _, _ = assess_requalification(diagnostic, 60)
        self.assertEqual(assessment.qualification_status, "insufficient_evidence")

    def test_ambiguous_page_identity_blocks_fit_candidate_even_with_matching_bce(self):
        company = Company.objects.create(
            name="Retail Demo",
            enterprise_number="0123456749",
            domain="retailer.example",
            region="brussels",
            nace_codes=["47640"],
        )
        Campaign.objects.create(name="Retail", segment=Campaign.Segment.RETAIL)
        run = AgentRun.objects.create(
            workflow_type="discovery_orchestration",
            status=AgentRun.Status.COMPLETED,
            result_data={
                "company_diagnostics": [
                    {
                        "name": company.name,
                        "enterprise_number": company.enterprise_number,
                        "nace_codes": ["47640"],
                        "pages": [
                            {
                                "http_status": 200,
                                "identity": {
                                    "status": "ambiguous",
                                    "reason": "The explicit BCE number conflicts.",
                                },
                                "facts_detected": [
                                    {
                                        "category": "product_service",
                                        "excerpt": "Jeux & Jouets",
                                        "source_url": "https://retailer.example/",
                                    }
                                ],
                            }
                        ],
                    }
                ]
            },
        )
        report = reassess_completed_run(run, apply=True)
        self.assertEqual(
            report["results"][0]["qualification_status"], "insufficient_evidence"
        )
        self.assertIn("ambiguous company identity", report["results"][0]["reasons"][-1])
        self.assertEqual(DiscoveryCandidate.objects.count(), 0)

    def test_apply_is_idempotent_and_accounts_only_candidate_retention(self):
        user = get_user_model().objects.create_user(username="policy-reviewer")
        now = timezone.now()
        SourceRetentionPolicy.objects.create(
            source_key="website",
            approved=True,
            approval_reference="HIVELAB-WEB-ACCESS-POLICY-001",
            approved_at=now,
            approved_by=user,
            signals_retention_days=180,
        )
        company = Company.objects.create(
            name="Serneels - Jeux & Jouets",
            enterprise_number="0123456749",
            domain="serneels.example",
            region="brussels",
            nace_codes=["47640"],
        )
        Campaign.objects.create(name="Retail", segment=Campaign.Segment.RETAIL)
        run = AgentRun.objects.create(
            workflow_type="discovery_orchestration",
            status=AgentRun.Status.COMPLETED,
            started_at=now - timedelta(days=1),
            input_data={
                "simulation": False,
                "website_budget_key": WebsitePilotBudget.Key.S2_P09,
            },
            result_data={
                "company_diagnostics": [
                    {
                        "name": "Serneels",
                        "enterprise_number": company.enterprise_number,
                        "region": "brussels",
                        "nace_codes": ["47640"],
                        "pages": [
                            {
                                "url": "https://serneels.example/",
                                "http_status": 200,
                                "facts_detected": [
                                    {
                                        "category": "company_name",
                                        "value": "Serneels - Jeux & Jouets",
                                        "excerpt": "Serneels - Jeux & Jouets",
                                        "source_url": "https://serneels.example/",
                                        "verification_status": "unverified",
                                    }
                                ],
                            }
                        ],
                        "opportunity_signals": [],
                    }
                ]
            },
        )

        preview = reassess_completed_run(run, apply=False)
        self.assertEqual(preview["candidates_eligible"], 1)
        self.assertEqual(preview["candidates_created"], [])
        self.assertEqual(DiscoveryCandidate.objects.count(), 0)
        run.refresh_from_db()
        self.assertNotIn("s2p10_reassessment", run.result_data)

        first = reassess_completed_run(run, apply=True)
        second = reassess_completed_run(run, apply=True)

        self.assertEqual(first["results"][0]["qualification_status"], "qualified_fit")
        self.assertEqual(first["results"][0]["intent_score"], None)
        self.assertEqual(len(first["candidates_created"]), 1)
        self.assertEqual(second["candidates_created"], [])
        self.assertEqual(len(second["candidate_ids"]), 1)
        self.assertEqual(DiscoveryCandidate.objects.count(), 1)
        candidate = DiscoveryCandidate.objects.get()
        self.assertEqual(candidate.opportunity_type, "qualified_fit")
        self.assertEqual(
            candidate.review_status,
            DiscoveryCandidate.ReviewStatus.PENDING,
        )
        self.assertEqual(candidate.provenance_metadata["confidence"], "medium")
        self.assertIsNone(candidate.source_record_id)
        self.assertEqual(candidate.matched_company_id, company.pk)
        self.assertEqual(CompanySignal.objects.count(), 0)
        usage = DiscoveryPilotUsage.objects.get(agent_run=run)
        self.assertEqual(usage.candidates_retained, 1)
        self.assertEqual(usage.enrichment_pages_attempted, 0)
        self.assertEqual(usage.enrichment_http_requests_attempted, 0)
        budget = WebsitePilotBudget.objects.get(key=WebsitePilotBudget.Key.S2_P09)
        self.assertEqual(budget.candidates_retained, 1)
        self.assertEqual(budget.companies_attempted, 0)
        self.assertEqual(budget.pages_attempted, 0)
        self.assertEqual(budget.http_requests_attempted, 0)

        run.refresh_from_db()
        saved = run.result_data["s2p10_reassessment"]["results"][0]
        self.assertEqual(saved["intent_status"], "not_observed")
        self.assertTrue(saved["independent_evidence"])

        later_run = AgentRun.objects.create(
            workflow_type="bce_website_pilot",
            status=AgentRun.Status.COMPLETED,
            started_at=now,
            result_data={"company_diagnostics": run.result_data["company_diagnostics"]},
        )
        later = reassess_completed_run(
            later_run, apply=True, skip_existing_companies=True
        )
        self.assertTrue(later["results"][0]["candidate_skipped_existing_company"])
        self.assertEqual(later["candidates_created"], [])
        self.assertEqual(DiscoveryCandidate.objects.count(), 1)
