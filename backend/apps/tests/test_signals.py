import hashlib
import json
from datetime import UTC, datetime, timedelta

import pytest
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.campaigns.models import Campaign
from apps.companies.models import Company
from apps.discovery.models import DataSource, SourceRecord, SourceRetentionPolicy
from apps.signals.models import CompanySignal
from apps.signals.services import (
    SignalDetectionService,
    SignalEvidenceError,
)

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def approved_website_retention_policy():
    approver = get_user_model().objects.create_user(username="website-policy-approver")
    SourceRetentionPolicy.objects.create(
        source_key="website",
        approved=True,
        approval_reference="test-only",
        approved_at=timezone.now(),
        approved_by=approver,
        source_records_retention_days=30,
        result_urls_retention_days=30,
        result_titles_retention_days=30,
        result_excerpts_retention_days=30,
        fingerprints_retention_days=30,
        page_content_retention_days=30,
        facts_retention_days=30,
        signals_retention_days=30,
        signal_evidence_retention_days=30,
        technical_metadata_retention_days=30,
        audit_metadata_retention_days=30,
    )


def seed_campaigns() -> dict[str, Campaign]:
    call_command("seed_campaigns", verbosity=0)
    return {campaign.segment: campaign for campaign in Campaign.objects.all()}


def create_company(name: str = "Example Company") -> Company:
    return Company.objects.create(
        name=name,
        website="https://example.test/",
        domain="example.test",
    )


def create_website_record(
    company: Company,
    excerpt: str | None,
    *,
    url: str = "https://example.test/",
    published_at: str | None = None,
    source_type: str = "website",
) -> SourceRecord:
    source = DataSource.objects.create(
        name=f"Source {url}",
        source_type=source_type,
    )
    content_hash = hashlib.sha256(f"<p>{excerpt or ''}</p>".encode()).hexdigest()
    facts = []
    if excerpt is not None:
        fact = {
            "category": "technology_mention",
            "source_url": url,
            "excerpt": excerpt,
            "verification_status": "unverified",
        }
        if published_at:
            fact["published_at"] = published_at
        facts.append(fact)
    metadata = {
        "page_type": "homepage",
        "crawl_authorization": "explicit_domain_allowlist",
        "site_terms_approval_reference": "test-only",
        "verification_status": "unverified",
        "content_sha256": content_hash,
        "facts": facts,
    }
    if published_at:
        metadata["published_at"] = published_at
    return SourceRecord.objects.create(
        company=company,
        source=source,
        url=url,
        title="Company",
        content_hash=content_hash,
        retrieved_at=datetime(2026, 11, 23, 12, 0, tzinfo=UTC),
        metadata=metadata,
    )


def test_odoo_mention_is_not_usage_but_explicit_usage_is_verified():
    campaigns = seed_campaigns()
    company = create_company()
    mention = create_website_record(company, "Discover the benefits of Odoo.")
    usage = create_website_record(
        company,
        "We use Odoo to manage our production.",
        url="https://example.test/operations",
        published_at="2026-10-12",
    )

    report = SignalDetectionService().process(
        company=company,
        campaign=campaigns[Campaign.Segment.ODOO],
        source_records=[mention, usage],
    )

    assert {
        (signal.signal_type, signal.verification_status) for signal in report.signals
    } == {
        ("odoo_mention", CompanySignal.VerificationStatus.UNVERIFIED),
        ("odoo_mention", CompanySignal.VerificationStatus.UNVERIFIED),
        ("odoo_usage", CompanySignal.VerificationStatus.VERIFIED),
    }
    usage_signal = CompanySignal.objects.get(signal_type="odoo_usage")
    assert usage_signal.evidence_excerpt == "We use Odoo to manage our production."
    assert usage_signal.source_record == usage
    assert usage_signal.published_at.date().isoformat() == "2026-10-12"
    assert usage_signal.observed_at == usage.retrieved_at
    assert usage_signal.rule_id == "odoo-usage-explicit"


def test_signal_retention_starts_at_detection_but_does_not_outlive_evidence():
    campaigns = seed_campaigns()
    company = create_company()
    record = create_website_record(
        company,
        "We use Odoo to manage our production.",
    )
    now = timezone.now()
    record.retrieved_at = now - timedelta(days=25)
    record.retention_expires_at = now + timedelta(days=365)
    record.save(update_fields=["retrieved_at", "retention_expires_at"])

    SignalDetectionService().process(
        company=company,
        campaign=campaigns[Campaign.Segment.ODOO],
        source_records=[record],
    )

    signal = CompanySignal.objects.get(signal_type="odoo_usage")
    assert signal.retention_expires_at == record.retrieved_at + timedelta(days=30)
    assert signal.retention_expires_at <= record.retention_expires_at


def test_explicit_hiring_and_integrator_search_are_distinct_signals():
    campaigns = seed_campaigns()
    company = create_company()
    hiring = create_website_record(
        company,
        "We are looking for an Odoo developer.",
    )
    integrator = create_website_record(
        company,
        "We are looking for an Odoo integrator for our ERP migration.",
        url="https://example.test/projects",
    )
    negated_integrator = create_website_record(
        company,
        "We are not looking for an Odoo integrator.",
        url="https://example.test/no-integrator",
    )

    SignalDetectionService().process(
        company=company,
        campaign=campaigns[Campaign.Segment.ODOO],
        source_records=[hiring, integrator, negated_integrator],
    )

    assert set(CompanySignal.objects.values_list("signal_type", flat=True)) == {
        "odoo_mention",
        "odoo_hiring",
        "integrator_search",
        "erp_migration",
    }
    assert CompanySignal.objects.filter(
        signal_type="odoo_hiring",
        verification_status=CompanySignal.VerificationStatus.VERIFIED,
    ).exists()
    assert not CompanySignal.objects.filter(
        source_record=negated_integrator,
        signal_type="integrator_search",
    ).exists()


@pytest.mark.parametrize(
    ("segment", "excerpt", "category"),
    [
        (
            Campaign.Segment.RETAIL,
            "Nous ouvrons un nouveau magasin à Namur.",
            "store_opening",
        ),
        (
            Campaign.Segment.RETAIL,
            "We are expanding our retail network in Wallonia.",
            "retail_expansion",
        ),
        (
            Campaign.Segment.RETAIL,
            "We are implementing a new POS system for our stores.",
            "pos_project",
        ),
        (
            Campaign.Segment.RETAIL,
            "We are implementing inventory management for our stores.",
            "inventory_project",
        ),
        (
            Campaign.Segment.RETAIL,
            "We are integrating our webshop with our ERP.",
            "ecommerce_integration",
        ),
        (
            Campaign.Segment.INDUSTRY,
            "Projet de mise en place de traçabilité en production.",
            "traceability_project",
        ),
        (
            Campaign.Segment.INDUSTRY,
            "We are implementing a warehouse management system.",
            "warehouse_project",
        ),
        (
            Campaign.Segment.INDUSTRY,
            "We are implementing ERP for production.",
            "manufacturing_erp",
        ),
        (
            Campaign.Segment.INDUSTRY,
            "We are deploying a barcode system for production.",
            "barcode_project",
        ),
    ],
)
def test_default_taxonomy_detects_explicit_campaign_projects(
    segment: str,
    excerpt: str,
    category: str,
):
    campaigns = seed_campaigns()
    company = create_company()
    record = create_website_record(
        company,
        excerpt,
        url=f"https://example.test/{category}",
    )

    report = SignalDetectionService().process(
        company=company,
        campaign=campaigns[segment],
        source_records=[record],
    )

    assert [signal.signal_type for signal in report.signals] == [category]
    signal = report.signals[0]
    assert signal.verification_status == CompanySignal.VerificationStatus.VERIFIED
    assert signal.evidence_excerpt == excerpt


def test_negated_usage_and_rfid_supplier_language_do_not_create_project_signals():
    campaigns = seed_campaigns()
    company = create_company()
    negated_odoo = create_website_record(
        company,
        "We do not use Odoo for our operations.",
    )
    odoo_supplier = create_website_record(
        company,
        "We help clients use Odoo for their operations.",
        url="https://example.test/odoo-services",
    )
    supplier_rfid = create_website_record(
        company,
        "We help manufacturers implement RFID tracking systems for clients.",
        url="https://example.test/services",
    )
    buyer_rfid = create_website_record(
        company,
        "We are implementing an RFID tracking system in our warehouse.",
        url="https://example.test/operations",
    )
    negated_store = create_website_record(
        company,
        "We are not opening a new store next month.",
        url="https://example.test/no-store",
    )

    service = SignalDetectionService()
    odoo_report = service.process(
        company=company,
        campaign=campaigns[Campaign.Segment.ODOO],
        source_records=[negated_odoo, odoo_supplier],
    )
    industry_report = service.process(
        company=company,
        campaign=campaigns[Campaign.Segment.INDUSTRY],
        source_records=[supplier_rfid, buyer_rfid],
    )
    service.process(
        company=company,
        campaign=campaigns[Campaign.Segment.RETAIL],
        source_records=[negated_store],
    )

    assert not CompanySignal.objects.filter(signal_type="odoo_usage").exists()
    assert not CompanySignal.objects.filter(
        source_record=odoo_supplier,
        signal_type="odoo_usage",
    ).exists()
    assert not CompanySignal.objects.filter(
        source_record=supplier_rfid,
        signal_type="rfid_project",
    ).exists()
    assert CompanySignal.objects.filter(
        source_record=buyer_rfid,
        signal_type="rfid_project",
        verification_status=CompanySignal.VerificationStatus.VERIFIED,
    ).exists()
    assert not CompanySignal.objects.filter(
        source_record=negated_store,
        signal_type="store_opening",
    ).exists()
    assert all(
        signal.verification_status == CompanySignal.VerificationStatus.UNVERIFIED
        for signal in odoo_report.signals
    )
    assert industry_report.stats["signals_created"] == 2


def test_same_observation_is_updated_on_reimport_and_distinct_sources_are_retained():
    campaigns = seed_campaigns()
    company = create_company()
    first_source = create_website_record(
        company,
        "We use Odoo to manage production.",
    )
    second_source = create_website_record(
        company,
        "We use Odoo to manage production.",
        url="https://example.test/operations",
    )
    service = SignalDetectionService()
    campaign = campaigns[Campaign.Segment.ODOO]

    first = service.process(
        company=company,
        campaign=campaign,
        source_records=[first_source],
    )
    second = service.process(
        company=company,
        campaign=campaign,
        source_records=[first_source],
    )
    service.process(company=company, campaign=campaign, source_records=[second_source])

    assert first.stats["signals_created"] == 2
    assert second.stats["signals_unchanged"] == 2
    assert CompanySignal.objects.filter(signal_type="odoo_usage").count() == 2
    assert CompanySignal.objects.filter(signal_type="odoo_mention").count() == 2
    assert CompanySignal.objects.values("source_record_id").distinct().count() == 2


def test_rejected_status_is_not_overwritten_by_reimport():
    campaigns = seed_campaigns()
    company = create_company()
    record = create_website_record(company, "We use Odoo to manage production.")
    service = SignalDetectionService()
    campaign = campaigns[Campaign.Segment.ODOO]
    service.process(company=company, campaign=campaign, source_records=[record])

    signal = CompanySignal.objects.get(signal_type="odoo_usage")
    signal.verification_status = CompanySignal.VerificationStatus.REJECTED
    signal.save(update_fields=["verification_status"])

    report = service.process(
        company=company, campaign=campaign, source_records=[record]
    )

    signal.refresh_from_db()
    assert signal.verification_status == CompanySignal.VerificationStatus.REJECTED
    assert report.stats["rejected_preserved"] == 1


def test_search_snippets_without_company_page_provenance_or_evidence_are_rejected():
    campaigns = seed_campaigns()
    company = create_company()
    search_record = create_website_record(
        company,
        "We use Odoo to manage production.",
        source_type="web_search",
    )
    unauthorized_record = create_website_record(
        company,
        "We use Odoo to manage production.",
        url="https://example.test/unauthorized",
    )
    unauthorized_record.metadata.pop("crawl_authorization")
    unauthorized_record.save(update_fields=["metadata"])
    no_evidence = create_website_record(company, None, url="https://example.test/about")
    campaign = campaigns[Campaign.Segment.ODOO]

    report = SignalDetectionService().process(
        company=company,
        campaign=campaign,
        source_records=[search_record, unauthorized_record, no_evidence],
    )

    assert CompanySignal.objects.count() == 0
    assert report.stats["records_rejected"] == 2
    assert report.stats["facts_rejected"] == 0


def test_database_rejects_signal_without_an_evidence_excerpt():
    campaigns = seed_campaigns()
    company = create_company()
    record = create_website_record(company, None)

    with pytest.raises(IntegrityError), transaction.atomic():
        CompanySignal.objects.create(
            company=company,
            campaign=campaigns[Campaign.Segment.ODOO],
            source_record=record,
            signal_type="odoo_usage",
            description="Missing evidence",
            evidence_excerpt="",
            evidence_hash="",
            rule_id="",
            confidence=0.9,
            observed_at=record.retrieved_at,
        )


def test_source_record_from_another_company_is_rejected():
    campaigns = seed_campaigns()
    company = create_company()
    other_company = create_company("Other Company")
    record = create_website_record(other_company, "We use Odoo to manage production.")

    with pytest.raises(SignalEvidenceError, match="different company"):
        SignalDetectionService().process(
            company=company,
            campaign=campaigns[Campaign.Segment.ODOO],
            source_records=[record],
        )

    invalid_signal = CompanySignal(
        company=company,
        campaign=campaigns[Campaign.Segment.ODOO],
        source_record=record,
        signal_type="odoo_usage",
        description="Usage observation",
        evidence_excerpt="We use Odoo.",
        evidence_hash="d" * 64,
        rule_id="odoo-usage-explicit",
        confidence=0.9,
        observed_at=record.retrieved_at,
    )
    with pytest.raises(ValidationError, match="different company"):
        invalid_signal.full_clean()


def test_personal_contact_details_are_not_copied_into_signals():
    campaigns = seed_campaigns()
    company = create_company()
    record = create_website_record(
        company,
        "Jane Doe uses Odoo. Contact jane@example.test or call +32 2 555 1234.",
    )

    report = SignalDetectionService().process(
        company=company,
        campaign=campaigns[Campaign.Segment.ODOO],
        source_records=[record],
    )

    assert CompanySignal.objects.count() == 0
    assert "Jane Doe" not in json.dumps(
        [signal.description for signal in report.signals]
    )
    assert "jane@example.test" not in json.dumps(report.stats)


def test_custom_campaign_signal_rules_are_preserved_and_extensible():
    campaigns = seed_campaigns()
    campaign = campaigns[Campaign.Segment.ODOO]
    custom_config = {
        "rules": [
            {
                "id": "custom-pilot",
                "category": "pilot_project",
                "classification": "project",
                "patterns": [r"\bpilot of custom system\b"],
                "exclude_patterns": [],
                "confidence": 0.88,
            }
        ]
    }
    campaign.filters["signals"] = custom_config
    campaign.save(update_fields=["filters"])
    call_command("seed_campaigns", verbosity=0)
    campaign.refresh_from_db()
    assert campaign.filters["signals"] == custom_config

    company = create_company()
    record = create_website_record(company, "We announce a pilot of custom system.")
    report = SignalDetectionService().process(
        company=company,
        campaign=campaign,
        source_records=[record],
    )

    assert len(report.signals) == 1
    assert report.signals[0].signal_type == "pilot_project"
    assert report.signals[0].rule_id == "custom-pilot"
    campaign.full_clean()


def test_campaign_rejects_invalid_signal_configuration():
    campaign = Campaign(
        name="Invalid",
        segment=Campaign.Segment.ODOO,
        filters={
            "signals": {
                "rules": [
                    {
                        "id": "broken-rule",
                        "category": "custom",
                        "classification": "project",
                        "patterns": ["("],
                        "confidence": 0.9,
                    }
                ]
            }
        },
    )

    with pytest.raises(ValidationError, match="filters"):
        campaign.full_clean()
