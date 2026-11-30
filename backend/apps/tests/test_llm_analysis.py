import hashlib
import json
import unittest
from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace

import httpx
from django.contrib import admin
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings
from django.utils import timezone

from apps.audit.models import AgentRun
from apps.campaigns.models import Campaign
from apps.companies.models import Company
from apps.discovery.admin import ProspectLLMAnalysisAdmin
from apps.discovery.llm.campaign_capabilities import load_campaign_capabilities
from apps.discovery.llm.commercial_hypotheses import (
    SCHEMA_VERSION,
    SCHEMA_VERSION_V3,
    assemble_hypotheses,
    assemble_hypotheses_v3,
    hypotheses_json_schema,
    hypotheses_v3_json_schema,
    prepare_hypotheses_candidate,
    prepare_hypotheses_v3_candidate,
)
from apps.discovery.llm.costs import max_output_tokens, maximum_call_cost
from apps.discovery.llm.providers import (
    LLMCompletion,
    LLMProviderError,
    MockLLMProvider,
    OllamaNativeProvider,
    OpenAICompatibleProvider,
)
from apps.discovery.llm.service import (
    AnalysisInputError,
    AnalysisOutputError,
    prepare_candidate,
    result_json_schema,
    validate_result,
)
from apps.discovery.management.commands.analyze_prospects_llm import (
    Command,
    ModelSelection,
)
from apps.discovery.models import DiscoveryCandidate, ProspectLLMAnalysis


class CommercialHypothesesV2Tests(unittest.TestCase):
    def setUp(self):
        self.source = {
            "source_id": "site:activity",
            "kind": "website_fact",
            "excerpt": "Stock changes during the day.",
            "source_url": "https://example.test/",
            "verification_status": "unverified",
        }
        company = SimpleNamespace(
            name="Example",
            enterprise_number="0123456749",
            region="brussels",
            nace_codes=["47716"],
            is_active=None,
        )
        self.prepared = SimpleNamespace(
            candidate=SimpleNamespace(matched_company=company),
            sources={"site:activity": self.source},
        )
        self.result = {
            "potential_opportunities": [
                {
                    "hypothesis": "If its website reflects current stock, "
                    "Inventory may help.",
                    "fact_ids": ["site:activity"],
                }
            ],
            "suggested_odoo_apps": [
                {
                    "app": "Inventory",
                    "condition": "If stock tracking needs improvement.",
                    "fact_ids": ["site:activity"],
                }
            ],
            "qualification_questions": ["How is stock tracked?"],
            "commercial_priority": "medium",
            "priority_reason": {
                "criteria": ["operational_fit"],
                "fact_ids": ["site:activity"],
            },
            "missing_information": ["The BCE-to-site relationship."],
        }

    def test_structural_validation_preserves_fact_and_labels_hypothesis(self):
        assembled = assemble_hypotheses(json.dumps(self.result), self.prepared)
        self.assertEqual(assembled["schema_version"], SCHEMA_VERSION)
        self.assertEqual(assembled["company"]["website_association"], "unverified")
        self.assertEqual(assembled["observed_facts"], [self.source])
        self.assertEqual(assembled["commercial_hypotheses"], self.result)
        self.assertEqual(
            hypotheses_json_schema(self.prepared.sources)["$defs"][
                "PotentialOpportunity"
            ]["properties"]["fact_ids"]["items"]["enum"],
            ["site:activity"],
        )

    def test_rejects_bad_schema_unknown_ids_apps_and_priority(self):
        for field, value in (
            ("unexpected", True),
            ("commercial_priority", "urgent"),
            (
                "suggested_odoo_apps",
                [
                    {
                        "app": "Imaginary",
                        "condition": "If useful",
                        "fact_ids": ["site:activity"],
                    }
                ],
            ),
            (
                "potential_opportunities",
                [{"hypothesis": "If useful", "fact_ids": ["site:invented"]}],
            ),
            ("priority_reason", {"criteria": ["operational_fit"], "fact_ids": []}),
            (
                "priority_reason",
                {"criteria": ["invented"], "fact_ids": ["site:activity"]},
            ),
        ):
            result = dict(self.result)
            result[field] = value
            with self.subTest(field=field), self.assertRaises(AnalysisOutputError):
                assemble_hypotheses(json.dumps(result), self.prepared)


class CommercialHypothesesV3Tests(unittest.TestCase):
    def setUp(self):
        company = SimpleNamespace(
            name="Example",
            enterprise_number="0123456749",
            region="brussels",
        )
        self.source = {
            "source_id": "site:activity",
            "kind": "website_fact",
            "excerpt": "Our stores sell home goods.",
            "source_url": "https://example.test/",
            "verification_status": "unverified",
        }
        self.prepared = SimpleNamespace(
            candidate=SimpleNamespace(matched_company=company),
            sources={"site:activity": self.source},
        )
        self.capabilities = load_campaign_capabilities()

    def test_v3_binds_campaigns_solutions_and_fact_ids(self):
        content = json.dumps(
            {
                "campaign_opportunities": [
                    {
                        "campaign": "retail",
                        "hypothesis": (
                            "If store operations require it, a retail POS could "
                            "be evaluated."
                        ),
                        "fact_ids": ["site:activity"],
                        "solution_ids": ["retail_pos"],
                    }
                ],
                "qualification_questions": ["Which checkout workflows are used?"],
                "missing_information": ["Current systems are unknown."],
            }
        )
        assembled = assemble_hypotheses_v3(
            content,
            self.prepared,
            selected_campaigns=["retail", "odoo"],
            capabilities=self.capabilities,
        )
        self.assertEqual(assembled["schema_version"], SCHEMA_VERSION_V3)
        self.assertEqual(assembled["selected_campaigns"], ["retail", "odoo"])
        self.assertEqual(
            assembled["commercial_hypotheses"]["campaign_opportunities"][0][
                "solution_ids"
            ],
            ["retail_pos"],
        )
        schema = hypotheses_v3_json_schema(
            self.prepared.sources,
            ["retail", "odoo"],
            self.capabilities,
        )
        opportunity = schema["$defs"]["CampaignOpportunity"]["properties"]
        self.assertEqual(opportunity["campaign"]["enum"], ["retail", "odoo"])
        self.assertEqual(opportunity["fact_ids"]["items"]["enum"], ["site:activity"])
        self.assertIn("retail_pos", opportunity["solution_ids"]["items"]["enum"])

    def test_v3_rejects_unselected_campaigns_unsupported_solutions_and_facts(self):
        template = {
            "campaign_opportunities": [
                {
                    "campaign": "retail",
                    "hypothesis": "If relevant, this could be reviewed.",
                    "fact_ids": ["site:activity"],
                    "solution_ids": ["retail_pos"],
                }
            ],
            "qualification_questions": ["What should be reviewed?"],
            "missing_information": [],
        }
        invalid_values = (
            ("campaign", "industry"),
            ("solution_ids", ["production"]),
            ("fact_ids", ["site:invented"]),
        )
        for field, value in invalid_values:
            response = json.loads(json.dumps(template))
            response["campaign_opportunities"][0][field] = value
            with self.subTest(field=field), self.assertRaises(AnalysisOutputError):
                assemble_hypotheses_v3(
                    json.dumps(response),
                    self.prepared,
                    selected_campaigns=["retail", "odoo"],
                    capabilities=self.capabilities,
                )

    def test_mock_provider_returns_a_valid_empty_v3_analysis(self):
        provider = MockLLMProvider()
        completion = provider.complete(
            model="mock-v1",
            messages=[{"role": "user", "content": "{}"}],
            max_output_tokens=512,
            json_schema={"properties": {"campaign_opportunities": {}}},
        )
        assembled = assemble_hypotheses_v3(
            completion.content,
            self.prepared,
            selected_campaigns=["retail"],
            capabilities=self.capabilities,
        )
        self.assertEqual(
            assembled["commercial_hypotheses"]["campaign_opportunities"], []
        )

    def test_expired_evidence_is_not_prepared_for_v3(self):
        candidate = SimpleNamespace(
            retention_expires_at=timezone.now() - timedelta(seconds=1)
        )
        with self.assertRaisesRegex(AnalysisInputError, "evidence has expired"):
            prepare_hypotheses_v3_candidate(
                candidate,
                evidence_run=SimpleNamespace(),
                campaigns=[{"segment": "retail", "name": "Retail"}],
                capabilities=self.capabilities,
            )

    def test_v3_uses_only_retained_facts_and_rejects_ambiguous_identity(self):
        source_url = "https://example.test/"
        company = SimpleNamespace(
            name="Example",
            enterprise_number="0123456749",
            region="brussels",
            nace_codes=[],
            is_simulated=False,
        )
        diagnostic = {
            "enterprise_number": company.enterprise_number,
            "pages": [
                {
                    "url": source_url,
                    "http_status": 200,
                    "retrieved_at": timezone.now().isoformat(),
                    "raw_html": "<html>private body is never sent</html>",
                    "facts_detected": [
                        {
                            "category": "product_service",
                            "excerpt": "A specific retained product-range fact.",
                            "source_url": source_url,
                        }
                    ],
                }
            ],
        }
        evidence_run = SimpleNamespace(
            result_data={"company_diagnostics": [diagnostic]}
        )
        candidate = SimpleNamespace(
            matched_company=company,
            agent_run=evidence_run,
            retention_expires_at=timezone.now() + timedelta(days=365),
        )
        prepared = prepare_hypotheses_v3_candidate(
            candidate,
            evidence_run=evidence_run,
            campaigns=[{"segment": "retail", "name": "Retail"}],
            capabilities=self.capabilities,
        )
        prompt = prepared.messages[1]["content"]
        self.assertIn("A specific retained product-range fact.", prompt)
        self.assertNotIn("raw_html", prompt)
        self.assertNotIn("private body", prompt)
        self.assertNotIn("deterministic_scores", prompt)

        diagnostic["pages"][0]["identity"] = {
            "status": "ambiguous",
            "bce_conflict": False,
        }
        with self.assertRaisesRegex(AnalysisInputError, "identity is ambiguous"):
            prepare_hypotheses_v3_candidate(
                candidate,
                evidence_run=evidence_run,
                campaigns=[{"segment": "retail", "name": "Retail"}],
                capabilities=self.capabilities,
            )

    def test_v3_refuses_company_name_only_or_generic_heading_facts(self):
        source_url = "https://example.test/"
        company = SimpleNamespace(
            name="Example",
            enterprise_number="0123456749",
            region="brussels",
            nace_codes=[],
            is_simulated=False,
        )
        for category, excerpt in (
            ("company_name", "Example Ltd"),
            ("product_service", "Products"),
        ):
            with self.subTest(category=category, excerpt=excerpt):
                evidence_run = SimpleNamespace(
                    result_data={
                        "company_diagnostics": [
                            {
                                "enterprise_number": company.enterprise_number,
                                "pages": [
                                    {
                                        "url": source_url,
                                        "facts_detected": [
                                            {
                                                "category": category,
                                                "excerpt": excerpt,
                                                "source_url": source_url,
                                            }
                                        ],
                                    }
                                ],
                            }
                        ]
                    }
                )
                candidate = SimpleNamespace(
                    matched_company=company,
                    agent_run=evidence_run,
                    retention_expires_at=timezone.now() + timedelta(days=365),
                )
                with self.assertRaisesRegex(
                    AnalysisInputError, "No exploitable persisted website facts"
                ):
                    prepare_hypotheses_v3_candidate(
                        candidate,
                        evidence_run=evidence_run,
                        campaigns=[{"segment": "retail", "name": "Retail"}],
                        capabilities=self.capabilities,
                    )


class LLMResultValidationTests(unittest.TestCase):
    def setUp(self):
        self.sources = {
            "bce:company": {
                "source_id": "bce:company",
                "kind": "bce_company",
                "excerpt": "Example company",
                "source_url": None,
                "retrieved_at": None,
                "verification_status": "bce_record",
            },
            "site:activity": {
                "source_id": "site:activity",
                "kind": "website_fact",
                "excerpt": "Jeux & Jouets",
                "source_url": "https://example.test/",
                "retrieved_at": None,
                "verification_status": "unverified",
            },
        }

    def _mock_result(self):
        provider = MockLLMProvider()
        completion = provider.complete(
            model="mock-v1",
            messages=[
                {
                    "role": "user",
                    "content": json.dumps(
                        {
                            "company": {"name": "Example company"},
                            "sources": list(self.sources.values()),
                        }
                    ),
                }
            ],
            max_output_tokens=512,
            json_schema={},
        )
        return json.loads(completion.content)

    def test_mock_response_is_strictly_validated_and_sources_are_resolved(self):
        response = validate_result(
            json.dumps(self._mock_result()),
            self.sources,
        )

        self.assertEqual(response["verified_facts"], [])
        self.assertEqual(
            response["business_summary"]["references"][0]["source_id"],
            "bce:company",
        )
        self.assertEqual(response["human_recommendation"], "request_more_evidence")
        self.assertEqual(response["observed_facts"][0]["excerpt"], "Jeux & Jouets")
        self.assertEqual(response["business_summary"]["evidence_level"], "inferred")
        self.assertEqual(response["unknown"], response["missing_information"])

    def test_unknown_or_unverified_citations_are_rejected(self):
        response = self._mock_result()
        response["business_summary"]["source_ids"] = ["site:not-supplied"]
        with self.assertRaises(AnalysisOutputError, msg="unknown source ids"):
            validate_result(json.dumps(response), self.sources)

        response = self._mock_result()
        response["verified_fact_source_ids"] = ["site:activity"]
        with self.assertRaises(AnalysisOutputError):
            validate_result(json.dumps(response), self.sources)

    def test_extra_response_properties_are_rejected(self):
        with self.assertRaises(AnalysisOutputError):
            validate_result('{"invented": true}', self.sources)

    def test_unjustified_nace_website_and_software_assertions_are_rejected(self):
        response = self._mock_result()
        for text, reason in (
            ("NACE 25120 means manufacture of metal doors.", "NACE"),
            ("The company operates the website.", "website ownership"),
            ("Its website advertises products.", "website ownership"),
            ("They manage orders within their ERP system.", "software use"),
        ):
            response["business_summary"]["text"] = text
            with self.subTest(text=text):
                with self.assertRaisesRegex(AnalysisOutputError, reason):
                    validate_result(json.dumps(response), self.sources)

    def test_conditional_software_hypothesis_remains_permitted(self):
        response = self._mock_result()
        response["business_summary"]["text"] = (
            "The company may use an ERP, but this is unknown."
        )
        validate_result(json.dumps(response), self.sources)

    def test_provider_schema_only_allows_available_and_verified_sources(self):
        schema = result_json_schema(self.sources)
        allowed = schema["$defs"]["EvidenceBoundStatement"]["properties"]["source_ids"]
        self.assertEqual(
            set(allowed["items"]["enum"]), {"bce:company", "site:activity"}
        )
        self.assertEqual(
            schema["properties"]["verified_fact_source_ids"]["maxItems"], 0
        )
        self.sources["site:activity"]["verification_status"] = "verified"
        schema = result_json_schema(self.sources)
        self.assertEqual(
            schema["properties"]["verified_fact_source_ids"]["items"]["enum"],
            ["site:activity"],
        )

    def test_truncated_ollama_output_is_not_accepted_as_a_fiche(self):
        class TruncatedProvider:
            def complete(self, **kwargs):
                return LLMCompletion(
                    content=json.dumps(self_result),
                    input_tokens=20,
                    output_tokens=30,
                    metrics={"done_reason": "length"},
                )

        self_result = self._mock_result()
        call = SimpleNamespace(
            provider=TruncatedProvider(),
            selection=ModelSelection("ollama", "local"),
            prepared=SimpleNamespace(messages=[], sources=self.sources),
            output_token_limit=30,
        )
        with self.assertRaisesRegex(LLMProviderError, "token limit"):
            Command()._execute_calls([call], None, None)

    @override_settings(LLM_MAX_TOKENS_PER_COMPANY=256)
    def test_input_upper_bound_leaves_a_positive_output_limit(self):
        self.assertEqual(max_output_tokens(200), 56)
        with self.assertRaises(LLMProviderError):
            max_output_tokens(256)

    @override_settings(LLM_MAX_TOKENS_PER_COMPANY=10000, LLM_MAX_OUTPUT_TOKENS=512)
    def test_output_budget_is_capped_independently_of_total_tokens(self):
        self.assertEqual(max_output_tokens(1000), 512)
        self.assertEqual(max_output_tokens(9700), 300)

    @override_settings(
        LLM_MODEL_PRICING={
            "openai_compatible:frontier-test": {
                "input_usd_per_1m_tokens": 2,
                "output_usd_per_1m_tokens": 8,
            }
        }
    )
    def test_paid_budget_uses_selected_model_rates(self):
        self.assertEqual(
            maximum_call_cost("openai_compatible", "frontier-test", 1000, 500),
            Decimal("0.006"),
        )
        with self.assertRaises(LLMProviderError):
            maximum_call_cost("openai_compatible", "unpriced", 1000, 500)

    def test_paid_provider_requires_both_live_and_paid_authorization(self):
        command = Command()
        with self.assertRaises(CommandError, msg="live"):
            command._validate_authorizations(
                [ModelSelection("openai_compatible", "frontier-test")],
                {"live": False, "authorize_paid": False},
            )
        with self.assertRaises(CommandError, msg="paid"):
            command._validate_authorizations(
                [ModelSelection("openai_compatible", "frontier-test")],
                {"live": True, "authorize_paid": False},
            )

    def test_openai_compatible_adapter_checks_model_and_parses_usage(self):
        requests = []

        def respond(request):
            requests.append(request)
            if request.url.path == "/v1/models":
                return httpx.Response(200, json={"data": [{"id": "test-model"}]})
            return httpx.Response(
                200,
                json={
                    "choices": [{"message": {"content": '{"ok": true}'}}],
                    "usage": {"prompt_tokens": 23, "completion_tokens": 7},
                },
            )

        provider = OpenAICompatibleProvider(
            base_url="https://llm.example/v1",
            api_key="test-key",
            timeout_seconds=1,
            transport=httpx.MockTransport(respond),
        )
        try:
            provider.check_model_available("test-model")
            completion = provider.complete(
                model="test-model",
                messages=[{"role": "user", "content": "test"}],
                max_output_tokens=50,
                json_schema={},
            )
        finally:
            provider.close()

        self.assertEqual([request.method for request in requests], ["GET", "POST"])
        self.assertEqual(completion.input_tokens, 23)
        self.assertEqual(completion.output_tokens, 7)
        self.assertEqual(requests[1].url.path, "/v1/chat/completions")

    def test_ollama_native_adapter_checks_local_model_and_reads_counts(self):
        requests = []

        def respond(request):
            requests.append(request)
            if request.url.path == "/api/tags":
                return httpx.Response(200, json={"models": [{"name": "local:latest"}]})
            return httpx.Response(
                200,
                json={
                    "message": {"content": '{"ok": true}', "thinking": "private"},
                    "prompt_eval_count": 31,
                    "eval_count": 9,
                    "load_duration": 2000000,
                    "prompt_eval_duration": 3000000,
                    "eval_duration": 4000000,
                    "done_reason": "stop",
                },
            )

        provider = OllamaNativeProvider(
            base_url="http://host.docker.internal:11434",
            timeout_seconds=1,
            think=False,
            transport=httpx.MockTransport(respond),
        )
        try:
            provider.check_model_available("local")
            completion = provider.complete(
                model="local",
                messages=[{"role": "user", "content": "test"}],
                max_output_tokens=50,
                json_schema={"type": "object"},
            )
        finally:
            provider.close()

        self.assertEqual([request.method for request in requests], ["GET", "POST"])
        self.assertEqual(completion.input_tokens, 31)
        self.assertEqual(completion.output_tokens, 9)
        self.assertEqual(requests[1].url.path, "/api/chat")
        self.assertFalse(json.loads(requests[1].content)["think"])
        self.assertEqual(completion.metrics["load_duration_ns"], 2000000)
        self.assertEqual(completion.metrics["prompt_eval_duration_ns"], 3000000)
        self.assertEqual(completion.metrics["eval_duration_ns"], 4000000)
        self.assertTrue(completion.metrics["thinking_returned"])
        self.assertNotIn("private", str(completion.metrics))


class PersistedLLMInputTests(TestCase):
    @override_settings(LLM_OUTPUT_LANGUAGE="en")
    def test_prompt_uses_only_persisted_facts_and_excludes_html_and_contact_data(self):
        company = Company.objects.create(
            name="Example Toys",
            enterprise_number="0123456749",
            address="Private address must not be sent",
            region="brussels",
            nace_codes=["47640"],
        )
        campaign = Campaign.objects.create(
            name="Retail",
            segment=Campaign.Segment.RETAIL,
        )
        source_url = "https://example.test/"
        source_run = AgentRun.objects.create(
            workflow_type="discovery_orchestration",
            status=AgentRun.Status.COMPLETED,
            started_at=timezone.now() - timedelta(days=1),
            result_data={
                "company_diagnostics": [
                    {
                        "enterprise_number": company.enterprise_number,
                        "nace_codes": ["47640"],
                        "pages": [
                            {
                                "url": source_url,
                                "http_status": 200,
                                "retrieved_at": "2026-11-25T10:00:00+00:00",
                                "raw_html": "<html>must not be sent</html>",
                                "facts_detected": [
                                    {
                                        "category": "product_service",
                                        "excerpt": "Jeux & Jouets",
                                        "source_url": source_url,
                                        "verification_status": "unverified",
                                    },
                                    {
                                        "category": "product_service",
                                        "excerpt": "Products " + "x" * 350,
                                        "source_url": source_url,
                                    },
                                    {
                                        "category": "product_service",
                                        "excerpt": "Jeux & Jouets",
                                        "source_url": "https://example.test/other/",
                                    },
                                    {
                                        "category": "contact",
                                        "excerpt": "person@example.test",
                                        "source_url": source_url,
                                    },
                                    {
                                        "category": "operations",
                                        "excerpt": (
                                            "Le stockage ou l'accès technique est "
                                            "utilisé à des fins statistiques."
                                        ),
                                        "source_url": source_url,
                                    },
                                    {
                                        "category": "operations",
                                        "excerpt": "Our website uses cookies.",
                                        "source_url": source_url,
                                    },
                                    {
                                        "category": "operations",
                                        "excerpt": "Production was 30,000 in 1950.",
                                        "source_url": "https://example.test/history/",
                                    },
                                ],
                            }
                        ],
                        "s2p10_qualification": {
                            "fit_score": 65,
                            "intent_score": None,
                            "intent_status": "not_observed",
                        },
                    }
                ]
            },
        )
        candidate = DiscoveryCandidate.objects.create(
            agent_run=source_run,
            campaign=campaign,
            source_key="persisted-website-facts",
            source_url=source_url,
            title=company.name,
            opportunity_type="qualified_fit",
            proposed_name=company.name,
            proposed_enterprise_number=company.enterprise_number,
            region=company.region,
            discovered_at=timezone.now(),
            matched_company=company,
            fingerprint=hashlib.sha256(b"llm-candidate-test").hexdigest(),
        )

        prepared = prepare_candidate(candidate)
        prompt = prepared.messages[1]["content"]

        self.assertIn("Output language: en.", prepared.messages[0]["content"])
        with override_settings(LLM_OUTPUT_LANGUAGE="nl"):
            dutch = prepare_candidate(candidate)
        self.assertIn("Output language: nl.", dutch.messages[0]["content"])
        self.assertIn("Jeux & Jouets", dutch.messages[1]["content"])
        self.assertEqual(prepared.payload, dutch.payload)
        v2_input = prepare_hypotheses_candidate(candidate, evidence_run=source_run)
        self.assertNotIn("47640", v2_input.messages[1]["content"])
        self.assertNotIn("fit_score", v2_input.messages[1]["content"])
        self.assertIn("Jeux & Jouets", prompt)
        self.assertEqual(
            sum(
                item["excerpt"] == "Jeux & Jouets" for item in prepared.sources.values()
            ),
            1,
        )
        self.assertIn("47640", prompt)
        without_codes = prepare_candidate(candidate, include_nace_codes=False)
        self.assertNotIn("nace", without_codes.messages[1]["content"].casefold())
        self.assertNotIn("47640", without_codes.messages[1]["content"])
        self.assertNotEqual(prepared.fingerprint, without_codes.fingerprint)
        self.assertIn("not_observed", prompt)
        self.assertNotIn("raw_html", prompt)
        self.assertNotIn("<html>", prompt)
        self.assertNotIn("person@example.test", prompt)
        self.assertNotIn("fins statistiques", prompt)
        self.assertNotIn("Our website uses cookies", prompt)
        self.assertNotIn("Production was 30,000 in 1950", prompt)
        self.assertNotIn("Private address", prompt)
        self.assertIn("2026-11-25T10:00:00+00:00", prompt)

        later_run = AgentRun.objects.create(
            workflow_type="bce_website_pilot",
            status=AgentRun.Status.COMPLETED,
            result_data={
                "company_diagnostics": [
                    {
                        "enterprise_number": company.enterprise_number,
                        "pages": [
                            {
                                "url": source_url,
                                "facts_detected": [
                                    {
                                        "category": "operations",
                                        "excerpt": (
                                            "Notre atelier assure la fabrication."
                                        ),
                                        "source_url": source_url,
                                    }
                                ],
                            }
                        ],
                    }
                ]
            },
        )
        later_prompt = prepare_candidate(candidate, evidence_run=later_run).messages[1][
            "content"
        ]
        self.assertIn("Notre atelier", later_prompt)
        self.assertNotIn("Jeux & Jouets", later_prompt)
        later_run.result_data["company_diagnostics"][0]["pages"][0]["identity"] = {
            "status": "ambiguous"
        }
        with self.assertRaisesRegex(AnalysisInputError, "identity is ambiguous"):
            prepare_candidate(candidate, evidence_run=later_run)

        call_command(
            "analyze_prospects_llm",
            source_run_id=str(source_run.pk),
            provider="mock",
            model="mock-v1",
            apply=True,
        )
        analysis = ProspectLLMAnalysis.objects.get(candidate=candidate)
        response = analysis.response_data
        self.assertEqual(response["schema_version"], SCHEMA_VERSION)
        self.assertEqual(response["company"]["nace_codes"], ["47640"])
        self.assertIn(
            "Products " + "x" * 350,
            [fact["excerpt"] for fact in response["observed_facts"]],
        )
        self.assertEqual(
            analysis.agent_run.input_data["schema_version"], SCHEMA_VERSION
        )
        display = ProspectLLMAnalysisAdmin(
            ProspectLLMAnalysis, admin.site
        ).report_display(analysis)
        self.assertIn("Hypothèses commerciales non vérifiées", display)
        self.assertIn("statut du lien site", display)
        self.assertIn("Preuves limitées", display)
        legacy = ProspectLLMAnalysis(
            response_data={"business_summary": {"text": "Historical analysis"}}
        )
        self.assertIn(
            "Historical analysis",
            ProspectLLMAnalysisAdmin(ProspectLLMAnalysis, admin.site).report_display(
                legacy
            ),
        )

    def test_analysis_is_removed_with_retention_expired_candidate(self):
        company = Company.objects.create(
            name="Example Toys",
            enterprise_number="0123456749",
            region="brussels",
            nace_codes=["47640"],
        )
        campaign = Campaign.objects.create(
            name="Retail",
            segment=Campaign.Segment.RETAIL,
        )
        source_run = AgentRun.objects.create(
            workflow_type="discovery_orchestration",
            status=AgentRun.Status.COMPLETED,
        )
        execution = AgentRun.objects.create(
            workflow_type="prospect_llm_analysis",
            status=AgentRun.Status.COMPLETED,
        )
        candidate = DiscoveryCandidate.objects.create(
            agent_run=source_run,
            campaign=campaign,
            source_key="persisted-website-facts",
            source_url="https://example.test/",
            title=company.name,
            opportunity_type="qualified_fit",
            proposed_name=company.name,
            proposed_enterprise_number=company.enterprise_number,
            region=company.region,
            discovered_at=timezone.now(),
            matched_company=company,
            fingerprint=hashlib.sha256(b"llm-retention-test").hexdigest(),
        )
        ProspectLLMAnalysis.objects.create(
            agent_run=execution,
            source_run=source_run,
            candidate=candidate,
            provider="mock",
            model="mock-v1",
            input_fingerprint=hashlib.sha256(b"llm-input").hexdigest(),
        )

        candidate.delete()

        self.assertEqual(ProspectLLMAnalysis.objects.count(), 0)
