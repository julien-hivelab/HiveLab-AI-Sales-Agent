import json
from copy import deepcopy
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch

from django.test import SimpleTestCase, override_settings
from django.utils import timezone

from apps.discovery.llm.providers import LLMCompletion, LLMProviderError
from apps.discovery.odoo_content import (
    CommercialContentInputError,
    CommercialContentOutputError,
    generate_commercial_content,
    generate_odoo_content,
    render_commercial_html,
    render_reviewed_content,
)

EVIDENCE = {
    "schema_version": "commercial_hypotheses_v3",
    "company": {
        "name": "Example",
        "enterprise_number": "0123456749",
        "website_association": "unverified",
    },
    "selected_campaigns": ["odoo"],
    "fact_sources": [
        {
            "source_id": "site:1",
            "excerpt": '<script>alert("evidence")</script>',
            "source_url": 'javascript:alert("url")',
            "verification_status": '<img src=x onerror="bad">',
            "kind": "website_fact",
        }
    ],
    "commercial_hypotheses": {
        "campaign_opportunities": [
            {
                "campaign": "odoo",
                "hypothesis": "Peut-être une piste à explorer.",
                "fact_ids": ["site:1"],
                "solution_ids": ["erp_crm"],
            }
        ],
        "qualification_questions": ["Quelle est votre organisation ?"],
        "missing_information": ["Besoins inconnus."],
    },
}

DRAFT = {
    "summary": 'Hypothèse <script>alert("summary")</script>',
    "email_subject": "Échange éventuel",
    "email_body": "Bonjour,\nPouvons-nous en parler ?",
}


class FakeOllama:
    name = "ollama"

    def __init__(self, content=None, error=None):
        self.content = content if content is not None else json.dumps(DRAFT)
        self.error = error
        self.calls = []
        self.closed = False

    def complete(self, **kwargs):
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        return LLMCompletion(content=self.content, input_tokens=0, output_tokens=0)

    def close(self):
        self.closed = True


@override_settings(
    LLM_PROVIDER="ollama",
    LLM_MODEL="local-model",
    LLM_OUTPUT_LANGUAGE="fr",
    LLM_MAX_OUTPUT_TOKENS=512,
    LLM_MAX_TOKENS_PER_COMPANY=16384,
)
class CommercialContentTests(SimpleTestCase):
    def test_one_call_source_values_and_escaped_editable_result(self):
        provider = FakeOllama()
        source_before = deepcopy(EVIDENCE)
        result = generate_commercial_content(
            EVIDENCE, provider=provider, language="nl", signature="<Signature>"
        )
        self.assertEqual(len(provider.calls), 1)
        self.assertFalse(provider.closed)
        self.assertEqual(EVIDENCE, source_before)
        request = provider.calls[0]
        self.assertEqual(request["model"], "local-model")
        payload = json.loads(request["messages"][1]["content"])
        self.assertEqual(payload["language"], "nl")
        self.assertNotIn("<Signature>", request["messages"][1]["content"])
        self.assertEqual(
            result.sections["facts"][0]["excerpt"],
            EVIDENCE["fact_sources"][0]["excerpt"],
        )
        self.assertEqual(
            result.sections["facts"][0]["source_url"],
            EVIDENCE["fact_sources"][0]["source_url"],
        )
        self.assertEqual(
            result.sections["facts"][0]["verification_status"],
            EVIDENCE["fact_sources"][0]["verification_status"],
        )
        self.assertEqual(result.email_subject, DRAFT["email_subject"])
        self.assertEqual(result.email_body, DRAFT["email_body"] + "\n\n<Signature>")
        self.assertNotIn("<script>", result.description_html)
        self.assertNotIn("<img", result.description_html)
        self.assertNotIn("<Signature>", result.description_html)
        self.assertNotIn("<a ", result.description_html)
        self.assertIn("&lt;script&gt;", result.description_html)
        result.sections["summary"] = "<edited>"
        self.assertIn(
            "&lt;edited&gt;",
            render_commercial_html(
                result.sections, result.email_subject, result.email_body
            ),
        )

    def test_invalid_or_invented_json_is_rejected(self):
        cases = [
            "not JSON",
            '{"summary":"a","summary":"b","email_subject":"c","email_body":"d"}',
            json.dumps({**DRAFT, "extra": "unexpected"}),
            json.dumps({**DRAFT, "summary": 42}),
            json.dumps({**DRAFT, "email_subject": "Subject\nBcc: victim"}),
            json.dumps({**DRAFT, "email_body": "   "}),
        ]
        for content in cases:
            with (
                self.subTest(content=content),
                self.assertRaises(CommercialContentOutputError),
            ):
                generate_commercial_content(EVIDENCE, provider=FakeOllama(content))

    def test_invalid_evidence_fails_before_network(self):
        for mutate in (
            lambda x: x.update(schema_version="other"),
            lambda x: x["fact_sources"].append(x["fact_sources"][0]),
            lambda x: x["commercial_hypotheses"]["campaign_opportunities"][0].update(
                fact_ids=["invented"]
            ),
            lambda x: x["commercial_hypotheses"]["campaign_opportunities"][0].update(
                campaign="unselected"
            ),
        ):
            data = deepcopy(EVIDENCE)
            mutate(data)
            provider = FakeOllama()
            with self.assertRaises(CommercialContentInputError):
                generate_commercial_content(data, provider=provider)
            self.assertEqual(provider.calls, [])

    def test_paid_provider_and_budget_rejected_without_call(self):
        provider = FakeOllama()
        provider.name = "openai_compatible"
        with self.assertRaises(CommercialContentInputError):
            generate_commercial_content(EVIDENCE, provider=provider)
        with override_settings(LLM_PROVIDER="openai_compatible"):
            with patch("apps.discovery.odoo_content.create_provider") as factory:
                with self.assertRaises(CommercialContentInputError):
                    generate_commercial_content(EVIDENCE)
                factory.assert_not_called()
        with override_settings(LLM_MAX_TOKENS_PER_COMPANY=512):
            with self.assertRaises(CommercialContentInputError):
                generate_commercial_content(EVIDENCE, provider=FakeOllama())

    def test_owned_provider_is_closed_on_success_and_failure(self):
        for error in (None, LLMProviderError("offline")):
            provider = FakeOllama(error=error)
            with patch(
                "apps.discovery.odoo_content.create_provider", return_value=provider
            ) as factory:
                if error:
                    with self.assertRaises(LLMProviderError):
                        generate_commercial_content(EVIDENCE)
                else:
                    generate_commercial_content(EVIDENCE)
                factory.assert_called_once_with("ollama")
                self.assertTrue(provider.closed)

    def test_candidate_wrapper_and_reviewed_render_use_persisted_sources(self):
        manager = SimpleNamespace(
            filter=lambda **kwargs: SimpleNamespace(
                order_by=lambda *args: SimpleNamespace(
                    first=lambda: SimpleNamespace(response_data=EVIDENCE)
                )
            )
        )
        candidate = SimpleNamespace(
            pk="candidate",
            _state=SimpleNamespace(adding=False),
            matched_company=SimpleNamespace(
                name="Example",
                enterprise_number="0123456749",
                website="https://example.test",
                is_simulated=False,
            ),
            retention_expires_at=timezone.now() + timedelta(days=1),
            llm_analyses=manager,
        )
        provider = FakeOllama()
        result = generate_odoo_content(candidate, provider=provider)
        self.assertEqual(len(provider.calls), 1)
        self.assertEqual(result["name"], "Example")
        self.assertEqual(result["email_from"], "")
        self.assertEqual(result["sections"]["facts"][0]["source_id"], "site:1")
        html = render_reviewed_content(
            EVIDENCE,
            summary="Edited <summary>",
            email_subject="Subject",
            email_body="Body",
        )
        self.assertIn("&lt;summary&gt;", html)
        self.assertIn("site:1", html)
        self.assertIn("&lt;script&gt;", html)

        candidate.retention_expires_at = timezone.now() - timedelta(seconds=1)
        with self.assertRaises(CommercialContentInputError):
            generate_odoo_content(candidate, provider=provider)
        self.assertEqual(len(provider.calls), 1)

    def test_links_campaigns_solutions_and_limits_are_rendered_from_evidence(self):
        data = deepcopy(EVIDENCE)
        data["fact_sources"][0]["source_url"] = 'https://example.test/a?x=1&y="quoted"'
        data["company"]["record_status"] = "unverified <record>"
        data["confidence"] = "low <confidence>"
        data["limitations"] = ["identity not confirmed"]
        html = render_reviewed_content(
            data, summary="Summary", email_subject="Subject", email_body="Body"
        )
        self.assertIn(
            '<a href="https://example.test/a?x=1&amp;y=&quot;quoted&quot;">', html
        )
        self.assertIn("Odoo ERP / CRM:", html)
        self.assertIn("Odoo (odoo)", html)
        self.assertIn("Besoins inconnus.", html)
        self.assertIn("low &lt;confidence&gt;", html)
        self.assertIn("unverified &lt;record&gt;", html)
        self.assertIn("identity not confirmed", html)

    def test_unsafe_urls_are_inert_and_unsupported_solution_rejected(self):
        for url in (
            'javascript:alert("test")',
            "https://example.test/\n<script>",
            "https://example.test\\@evil.test/",
            "https://user:pass@example.test/",
            "//example.test/",
        ):
            data = deepcopy(EVIDENCE)
            data["fact_sources"][0]["source_url"] = url
            html = render_reviewed_content(
                data, summary="S", email_subject="S", email_body="B"
            )
            self.assertNotIn("<a ", html)
        data = deepcopy(EVIDENCE)
        data["commercial_hypotheses"]["campaign_opportunities"][0]["solution_ids"] = [
            "electronic_labels"
        ]
        with self.assertRaises(CommercialContentInputError):
            render_reviewed_content(
                data, summary="S", email_subject="S", email_body="B"
            )

    def test_language_explicit_verified_and_configured_fallback(self):
        data = deepcopy(EVIDENCE)
        provider = FakeOllama()
        data["company"]["preferred_language"] = "nl"
        generate_commercial_content(data, provider=provider)
        self.assertEqual(
            json.loads(provider.calls[-1]["messages"][1]["content"])["language"], "fr"
        )
        data["company"]["language_verification_status"] = "verified"
        generate_commercial_content(data, provider=provider)
        self.assertEqual(
            json.loads(provider.calls[-1]["messages"][1]["content"])["language"], "nl"
        )
        generate_commercial_content(data, provider=provider, language="en")
        self.assertEqual(
            json.loads(provider.calls[-1]["messages"][1]["content"])["language"], "en"
        )
