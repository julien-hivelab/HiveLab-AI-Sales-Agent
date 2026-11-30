from copy import deepcopy
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.utils import timezone

from apps.audit.models import AgentRun
from apps.campaigns.models import Campaign
from apps.companies.models import Company
from apps.discovery.models import (
    DataSource,
    DiscoveryCandidate,
    SourceRecord,
    SourceRetentionPolicy,
    WebsitePilotBudget,
)
from apps.discovery.s2p19_assessment import reassess_s2p19


class S2P19Tests(TestCase):
    def setUp(self):
        now = timezone.now()
        user = get_user_model().objects.create_user(username="policy-approver")
        SourceRetentionPolicy.objects.create(
            source_key="website",
            approved=True,
            approval_reference="approved",
            approved_at=now,
            approved_by=user,
            source_records_retention_days=30,
            facts_retention_days=20,
            signals_retention_days=40,
            signal_evidence_retention_days=25,
        )
        self.campaigns = {
            segment: Campaign.objects.create(name=segment, segment=segment)
            for segment in ("retail", "odoo", "industry")
        }
        self.company = Company.objects.create(
            name="Company",
            enterprise_number="0123456749",
            domain="company.example",
            region="wallonia",
        )
        self.diagnostic = {
            "enterprise_number": self.company.enterprise_number,
            "nace_codes": ["46360", "47640"],
            "pages": [
                {
                    "http_status": 200,
                    "identity": {"status": "pending", "bce_conflict": False},
                    "facts_detected": [
                        {
                            "category": "operations",
                            "excerpt": (
                                "Nous organisons la distribution de nos produits."
                            ),
                            "source_url": "https://company.example/operations",
                        }
                    ],
                }
            ],
            "opportunity_signals": [],
        }
        self.source = AgentRun.objects.create(
            workflow_type="bce_website_pilot",
            status=AgentRun.Status.COMPLETED,
            started_at=now - timedelta(days=1),
            input_data={"website_budget_key": WebsitePilotBudget.Key.S2_P18},
            result_data={"company_diagnostics": [self.diagnostic]},
        )

    def assess(self, *, apply=True, campaigns=None):
        return reassess_s2p19(
            self.source,
            campaigns=campaigns or ["retail", "odoo", "industry"],
            apply=apply,
        )

    def test_independent_assessments_and_idempotent_immutable_anchor(self):
        original = deepcopy(self.source.result_data)
        with patch("socket.socket.connect", side_effect=AssertionError("network")):
            report = self.assess()
            second = self.assess(campaigns=["industry"])
        row = report["results"][0]
        assessments = {item["segment"]: item for item in row["campaign_assessments"]}
        self.assertEqual(assessments["retail"]["potential"], "to_examine")
        self.assertEqual(assessments["odoo"]["potential"], "to_examine")
        self.assertEqual(assessments["industry"]["potential"], "unknown")
        self.assertEqual(row["intent_status"], "not_observed")
        self.assertEqual(row["evidence_quality"], "sufficient")
        self.assertTrue(row["analysis_eligible"])
        self.assertEqual(report["analysis_candidate_ids"], report["candidates_created"])
        self.assertEqual(
            assessments["retail"]["supporting_facts"][0]["source_url"],
            "https://company.example/operations",
        )
        candidate = DiscoveryCandidate.objects.get(pk=row["candidate_id"])
        self.assertIsNone(candidate.campaign)
        self.assertEqual(candidate.source_key, "s2p19-company")
        self.assertEqual(candidate.opportunity_type, "s2p19_evidence")
        self.assertEqual(
            candidate.retention_expires_at, self.source.started_at + timedelta(days=20)
        )
        self.assertEqual(
            len(candidate.provenance_metadata["s2p19"]["campaign_assessments"]), 3
        )
        self.assertEqual(second["results"][0]["candidate_id"], row["candidate_id"])
        self.assertEqual(second["candidates_created"], [])
        self.assertEqual(second["analysis_candidate_ids"], [])
        self.assertNotEqual(
            second["reassessment_run_id"], report["reassessment_run_id"]
        )
        candidate.refresh_from_db()
        self.assertEqual(
            len(candidate.provenance_metadata["s2p19"]["campaign_assessments"]), 3
        )
        self.source.refresh_from_db()
        self.assertEqual(self.source.result_data, original)
        self.assertEqual(
            WebsitePilotBudget.objects.get(
                pk=WebsitePilotBudget.Key.S2_P18
            ).candidates_retained,
            1,
        )
        persisted = AgentRun.objects.get(pk=report["reassessment_run_id"]).result_data
        self.assertNotIn("company.example", str(persisted))

    def test_insufficient_and_ambiguous_are_reported_without_anchor(self):
        insufficient = deepcopy(self.diagnostic)
        insufficient["pages"][0]["facts_detected"] = []
        ambiguous = deepcopy(self.diagnostic)
        ambiguous["pages"][0]["identity"]["status"] = "ambiguous"
        self.source.result_data = {"company_diagnostics": [insufficient, ambiguous]}
        self.source.save(update_fields=["result_data"])
        report = self.assess()
        self.assertEqual(len(report["results"]), 2)
        for result in report["results"]:
            self.assertEqual(result["evidence_quality"], "ambiguous")
            self.assertIsNone(result["candidate_id"])
            self.assertEqual(result["intent_status"], "unknown")
        self.assertEqual(report["candidates_created"], [])
        self.assertEqual(DiscoveryCandidate.objects.count(), 0)

    def test_insufficient_sector_lead_and_missing_company(self):
        self.diagnostic["pages"][0]["facts_detected"] = []
        missing = deepcopy(self.diagnostic)
        missing["enterprise_number"] = "0999999999"
        self.source.result_data = {"company_diagnostics": [self.diagnostic, missing]}
        self.source.save(update_fields=["result_data"])
        report = self.assess()
        self.assertEqual(len(report["results"]), 2)
        first = report["results"][0]
        self.assertEqual(first["evidence_quality"], "insufficient")
        self.assertIsNone(first["candidate_id"])
        retail = next(
            a for a in first["campaign_assessments"] if a["segment"] == "retail"
        )
        self.assertEqual(retail["potential"], "sector_lead")
        self.assertIn(
            "No exact persisted company match.", report["results"][1]["reasons"]
        )

    def test_cited_opportunity_is_separate_and_invalid_signals_are_ignored(self):
        self.diagnostic["pages"][0]["facts_detected"] = []
        self.diagnostic["opportunity_signals"] = [
            {
                "campaign": "industry",
                "status": "created",
                "opportunity_type": "industry_rfid",
                "observed_fact": "We are launching an RFID project.",
                "source_url": "https://company.example/news",
            }
        ]
        self.source.result_data = {"company_diagnostics": [self.diagnostic]}
        self.source.save(update_fields=["result_data"])
        result = self.assess()["results"][0]
        self.assertEqual(result["intent_status"], "not_observed")
        self.assertEqual(result["intent_evidence"], [])
        industry = next(
            a for a in result["campaign_assessments"] if a["segment"] == "industry"
        )
        self.assertEqual(industry["potential"], "to_examine")
        self.assertEqual(
            industry["opportunity_evidence"][0]["source_url"],
            "https://company.example/news",
        )
        self.assertFalse(result["analysis_eligible"])

    def test_only_explicit_need_is_purchase_intent_not_hiring_or_opening(self):
        self.diagnostic["opportunity_signals"] = [
            {
                "campaign": "odoo",
                "status": "created",
                "opportunity_type": "odoo_hiring",
                "observed_fact": "We are hiring an Odoo developer.",
                "source_url": "https://company.example/jobs",
                "expressed_need": False,
            },
            {
                "campaign": "retail",
                "status": "duplicate",
                "opportunity_type": "retail_store_opening",
                "observed_fact": "We are opening a new store.",
                "source_url": "https://company.example/news",
                "expressed_need": False,
            },
        ]
        self.source.result_data = {"company_diagnostics": [self.diagnostic]}
        self.source.save(update_fields=["result_data"])
        event_only = self.assess(apply=False)["results"][0]
        self.assertEqual(event_only["intent_status"], "not_observed")
        self.assertEqual(event_only["intent_evidence"], [])
        self.assertEqual(len(event_only["opportunity_evidence"]), 2)
        self.diagnostic["opportunity_signals"].append(
            {
                "campaign": "odoo",
                "status": "created",
                "opportunity_type": "odoo_project",
                "observed_fact": "We are looking for an ERP integrator.",
                "source_url": "https://company.example/request",
                "expressed_need": True,
            }
        )
        self.source.result_data = {"company_diagnostics": [self.diagnostic]}
        self.source.save(update_fields=["result_data"])
        row = self.assess()["results"][0]
        self.assertEqual(row["intent_status"], "observed")
        self.assertEqual(len(row["opportunity_evidence"]), 3)
        self.assertEqual(len(row["intent_evidence"]), 1)
        self.assertEqual(row["intent_evidence"][0]["opportunity_type"], "odoo_project")
        candidate = DiscoveryCandidate.objects.get(pk=row["candidate_id"])
        metadata = candidate.provenance_metadata["s2p19"]
        self.assertEqual(len(metadata["opportunity_evidence"]), 3)
        self.assertEqual(metadata["intent_evidence"], row["intent_evidence"])

    def test_non_operational_filtered_fact_creates_analyzable_anchor(self):
        self.diagnostic["pages"][0]["facts_detected"] = [
            {
                "category": "technology_mention",
                "excerpt": "Our team uses Odoo for its business systems.",
                "source_url": "https://company.example/systems",
            }
        ]
        self.source.result_data = {"company_diagnostics": [self.diagnostic]}
        self.source.save(update_fields=["result_data"])
        report = self.assess()
        row = report["results"][0]
        self.assertEqual(row["evidence_quality"], "sufficient")
        self.assertTrue(row["analysis_eligible"])
        self.assertEqual(report["analysis_candidate_ids"], [row["candidate_id"]])
        candidate = DiscoveryCandidate.objects.get(pk=row["candidate_id"])
        self.assertIn("Our team uses Odoo", candidate.observed_fact)
        retail = next(
            a for a in row["campaign_assessments"] if a["segment"] == "retail"
        )
        self.assertEqual(retail["supporting_facts"][0]["dimension"], "website_fact")
        self.assertEqual(
            retail["supporting_facts"][0]["source_url"],
            "https://company.example/systems",
        )

    def test_expired_non_operational_fact_cannot_create_anchor(self):
        website = DataSource.objects.create(name="Website", source_type="website")
        url = "https://company.example/systems"
        SourceRecord.objects.create(
            company=self.company,
            source=website,
            url=url,
            retrieved_at=timezone.now() - timedelta(days=2),
            retention_expires_at=timezone.now() - timedelta(seconds=1),
        )
        self.diagnostic["pages"][0]["facts_detected"] = [
            {
                "category": "technology_mention",
                "excerpt": "Our team uses Odoo for its business systems.",
                "source_url": url,
            }
        ]
        self.source.result_data = {"company_diagnostics": [self.diagnostic]}
        self.source.save(update_fields=["result_data"])
        report = self.assess()
        self.assertIsNone(report["results"][0]["candidate_id"])
        self.assertEqual(report["analysis_candidate_ids"], [])
        self.assertNotIn(url, str(report))

    def test_later_duplicate_diagnostic_can_support_anchor_but_not_llm_gate(self):
        first = deepcopy(self.diagnostic)
        first["pages"][0]["facts_detected"] = []
        second = deepcopy(first)
        second["pages"][0]["facts_detected"] = [
            {
                "category": "technology_mention",
                "excerpt": "Our team uses Odoo for its business systems.",
                "source_url": "https://company.example/systems",
            }
        ]
        self.source.result_data = {"company_diagnostics": [first, second]}
        self.source.save(update_fields=["result_data"])
        report = self.assess()
        self.assertEqual(len(report["results"]), 2)
        self.assertIsNotNone(report["results"][0]["candidate_id"])
        self.assertEqual(
            report["results"][0]["candidate_id"], report["results"][1]["candidate_id"]
        )
        self.assertFalse(report["results"][0]["analysis_eligible"])
        self.assertEqual(report["analysis_candidate_ids"], [])

    def test_existing_source_record_caps_expiry_and_expired_facts_are_not_exposed(self):
        website = DataSource.objects.create(name="Website", source_type="website")
        record = SourceRecord.objects.create(
            company=self.company,
            source=website,
            url="https://company.example/operations",
            retrieved_at=timezone.now() - timedelta(days=2),
            retention_expires_at=timezone.now() + timedelta(days=2),
        )
        report = self.assess()
        candidate = DiscoveryCandidate.objects.get(
            pk=report["results"][0]["candidate_id"]
        )
        self.assertEqual(candidate.retention_expires_at, record.retention_expires_at)
        record.retention_expires_at = timezone.now() - timedelta(seconds=1)
        record.save(update_fields=["retention_expires_at"])
        second = self.assess()
        result = second["results"][0]
        self.assertIsNone(result["candidate_id"])
        self.assertFalse(result["analysis_eligible"])
        self.assertEqual(result["evidence_quality"], "insufficient")
        self.assertNotIn("company.example/operations", str(second))

    def test_dry_run_does_not_write_and_rejects_nonselected_campaigns(self):
        report = self.assess(apply=False, campaigns=["retail"])
        self.assertIsNone(report["reassessment_run_id"])
        self.assertEqual(report["analysis_candidate_ids"], [])
        self.assertEqual(len(report["results"][0]["campaign_assessments"]), 1)
        self.assertFalse(DiscoveryCandidate.objects.exists())
        self.assertFalse(WebsitePilotBudget.objects.exists())

    def test_simulation_uses_synthetic_company_and_does_not_consume_budget(self):
        simulated = Company.objects.create(name="Synthetic", is_simulated=True)
        diagnostic = deepcopy(self.diagnostic)
        diagnostic["enterprise_number"] = ""
        diagnostic["simulated_company_id"] = str(simulated.pk)
        self.source.input_data = {"simulation": True}
        self.source.result_data = {"company_diagnostics": [diagnostic]}
        self.source.save(update_fields=["input_data", "result_data"])
        result = self.assess()["results"][0]
        candidate = DiscoveryCandidate.objects.get(pk=result["candidate_id"])
        self.assertEqual(candidate.source_key, "simulated-s2p19-company")
        self.assertTrue(candidate.provenance_metadata["simulation"])
        self.assertIsNone(candidate.retention_expires_at)
        self.assertFalse(WebsitePilotBudget.objects.exists())

    @override_settings(DISCOVERY_PILOT_MAX_CANDIDATES=1)
    def test_limit_keeps_later_companies_in_report(self):
        other = Company.objects.create(name="Other", enterprise_number="0123456757")
        second = deepcopy(self.diagnostic)
        second["enterprise_number"] = other.enterprise_number
        self.source.result_data = {"company_diagnostics": [self.diagnostic, second]}
        self.source.save(update_fields=["result_data"])
        report = self.assess()
        self.assertEqual(len(report["results"]), 2)
        self.assertEqual(len(report["candidates_created"]), 1)
        self.assertIsNone(report["results"][1]["candidate_id"])
        self.assertIn(
            "The reassessment candidate limit was reached.",
            report["results"][1]["reasons"],
        )

    def test_expired_evidence_and_disabled_campaign_are_rejected(self):
        self.source.started_at = timezone.now() - timedelta(days=21)
        self.source.save(update_fields=["started_at"])
        with self.assertRaisesRegex(ValueError, "expired"):
            self.assess()
        self.campaigns["industry"].enabled = False
        self.campaigns["industry"].save(update_fields=["enabled"])
        with self.assertRaisesRegex(ValueError, "enabled"):
            self.assess()
        self.assertFalse(
            AgentRun.objects.filter(workflow_type="s2p19_company_reassessment").exists()
        )
