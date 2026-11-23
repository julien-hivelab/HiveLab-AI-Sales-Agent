from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from threading import Barrier

import pytest
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.db import IntegrityError, connection, connections, transaction

from apps.campaigns.models import Campaign
from apps.campaigns.services import CampaignService
from apps.companies.models import Company
from apps.companies.services import CompanyService
from apps.discovery.models import DataSource, SourceRecord
from apps.discovery.tasks import health_check_task
from apps.qualification.models import Qualification
from apps.qualification.services import QualificationService
from apps.signals.models import CompanySignal

pytestmark = pytest.mark.django_db


def test_company_service_creates_and_deduplicates_by_valid_enterprise_number():
    original = CompanyService.create_or_update_company(
        name="Entreprise Démo",
        enterprise_number="BE 0123.456.749",
        region="Wallonie",
    )
    updated = CompanyService.create_or_update_company(
        name="Entreprise Démo SRL",
        enterprise_number="0123456749",
        region="Bruxelles",
    )

    assert original.pk == updated.pk
    assert Company.objects.count() == 1
    assert updated.enterprise_number == "0123456749"
    assert updated.region == "Bruxelles"
    assert CompanyService.find_existing_company("0123456749") == updated


def test_company_without_enterprise_number_is_not_deduplicated_by_name():
    first = CompanyService.create_or_update_company(name="Entreprise Démo")
    second = CompanyService.create_or_update_company(name="Entreprise Démo")

    assert first.pk != second.pk


def test_company_requires_canonical_enterprise_number_in_database():
    with pytest.raises(IntegrityError), transaction.atomic():
        Company.objects.create(name="Test", enterprise_number="0123.56749")
    with pytest.raises(IntegrityError), transaction.atomic():
        Company.objects.create(name="Test", enterprise_number="")


@pytest.mark.django_db(transaction=True)
def test_concurrent_company_creation_postgresql():
    if connection.vendor != "postgresql":
        pytest.skip("Concurrent insert semantics must be checked on PostgreSQL.")
    barrier = Barrier(2, timeout=10)

    def create_company():
        try:
            barrier.wait()
            return CompanyService.create_or_update_company(
                name="Entreprise concurrente", enterprise_number="0123456749"
            ).pk
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as executor:
        ids = list(executor.map(lambda _: create_company(), range(2)))
    assert ids[0] == ids[1]
    assert Company.objects.filter(enterprise_number="0123456749").count() == 1


def test_campaign_service_returns_enabled_campaigns_and_config():
    campaign = Campaign.objects.create(
        name="Odoo",
        segment=Campaign.Segment.ODOO,
        filters={"region": "Wallonie"},
        scoring_config={"signals": []},
    )
    Campaign.objects.create(
        name="Retail",
        segment=Campaign.Segment.RETAIL,
        enabled=False,
    )

    assert list(CampaignService.get_active_campaigns()) == [campaign]
    assert CampaignService.get_campaign_config("odoo") == {
        "filters": {"region": "Wallonie"},
        "scoring_config": {"signals": []},
        "scoring_version": 1,
    }


def test_seed_campaigns_command_is_idempotent():
    call_command("seed_campaigns", verbosity=0)
    campaign = Campaign.objects.get(segment=Campaign.Segment.ODOO)
    campaign.scoring_config = {"custom": 7}
    campaign.enabled = False
    campaign.save()
    call_command("seed_campaigns", verbosity=0)

    campaign.refresh_from_db()
    assert campaign.scoring_config == {"custom": 7}
    assert campaign.enabled is False
    assert Campaign.objects.count() == 3
    assert set(Campaign.objects.values_list("segment", flat=True)) == {
        "odoo",
        "retail",
        "industry",
    }


def test_health_check_task_returns_structured_worker_status():
    result = health_check_task()

    assert result["status"] == "ok"
    assert result["worker"] == "celery"
    assert result["checked_at"]


def test_qualification_service_allows_multiple_campaigns_and_upserts():
    company = Company.objects.create(name="Entreprise de test")
    odoo = Campaign.objects.create(name="Odoo", segment=Campaign.Segment.ODOO)
    retail = Campaign.objects.create(name="Retail", segment=Campaign.Segment.RETAIL)
    evaluated_at = datetime.now(UTC)

    first = QualificationService.create_or_update_qualification(
        company=company, campaign=odoo, score=75, evaluated_at=evaluated_at
    )
    same = QualificationService.create_or_update_qualification(
        company=company, campaign=odoo, score=80, evaluated_at=evaluated_at
    )
    other = QualificationService.create_or_update_qualification(
        company=company,
        campaign=retail,
        score=55,
        evaluated_at=evaluated_at,
        status=Qualification.Status.QUALIFIED,
    )

    assert first.pk == same.pk
    assert same.score == 80
    assert other.pk != first.pk
    assert Qualification.objects.filter(company=company).count() == 2
    assert list(QualificationService.get_qualified_companies()) == [company]


def test_qualification_service_records_campaign_version_and_rejects_invalid_status():
    company = Company.objects.create(name="Entreprise de test")
    campaign = Campaign.objects.create(
        name="Odoo", segment=Campaign.Segment.ODOO, scoring_version=3
    )
    arguments = {
        "company": company,
        "campaign": campaign,
        "score": 100,
        "evaluated_at": datetime.now(UTC),
    }
    qualification = QualificationService.create_or_update_qualification(**arguments)
    assert qualification.scoring_version == 3

    with pytest.raises(ValidationError):
        QualificationService.create_or_update_qualification(
            **arguments, status="invalid"
        )
    with pytest.raises(ValidationError):
        QualificationService.create_or_update_qualification(
            **arguments, scoring_version=0
        )
    with pytest.raises(ValidationError):
        QualificationService.create_or_update_qualification(
            **arguments, scoring_version=1.5
        )
    qualification.refresh_from_db()
    assert qualification.status == Qualification.Status.PENDING


@pytest.mark.parametrize("score", [-1, 101, 42.5, True])
def test_qualification_rejects_out_of_range_scores(score):
    company = Company.objects.create(name="Entreprise de test")
    campaign = Campaign.objects.create(name="Odoo", segment=Campaign.Segment.ODOO)

    with pytest.raises(ValueError, match="between 0 and 100"):
        QualificationService.create_or_update_qualification(
            company=company,
            campaign=campaign,
            score=score,
            evaluated_at=datetime.now(UTC),
        )


def test_qualification_database_constraint_rejects_duplicates():
    company = Company.objects.create(name="Entreprise de test")
    campaign = Campaign.objects.create(name="Odoo", segment=Campaign.Segment.ODOO)
    details = {
        "company": company,
        "campaign": campaign,
        "score": 50,
        "evaluated_at": datetime.now(UTC),
    }
    Qualification.objects.create(**details)

    with pytest.raises(IntegrityError), transaction.atomic():
        Qualification.objects.create(**details)


def test_signal_requires_a_verifiable_source_record():
    company = Company.objects.create(name="Entreprise de test")
    campaign = Campaign.objects.create(name="Odoo", segment=Campaign.Segment.ODOO)
    signal = CompanySignal(
        company=company,
        campaign=campaign,
        signal_type="hiring",
        description="Signal sans source",
        evidence_excerpt="Nous recrutons un profil Odoo.",
        evidence_hash="a" * 64,
        rule_id="odoo-hiring-explicit",
        confidence=0.8,
        observed_at=datetime.now(UTC),
    )

    with pytest.raises(ValidationError):
        signal.full_clean()
    with pytest.raises(IntegrityError), transaction.atomic():
        signal.save()

    source = DataSource.objects.create(name="Public", source_type="website")
    record = SourceRecord.objects.create(
        company=company,
        source=source,
        url="https://example.test/article",
        retrieved_at=datetime.now(UTC),
    )
    signal.source_record = record
    signal.full_clean()
    signal.save()


@pytest.mark.parametrize("url", ["", "not-a-url", "ftp://example.test/article"])
def test_signal_rejects_source_without_usable_url(url):
    company = Company.objects.create(name="Entreprise de test")
    campaign = Campaign.objects.create(name="Odoo", segment=Campaign.Segment.ODOO)
    source = DataSource.objects.create(name="Public", source_type="website")
    record = SourceRecord.objects.create(
        company=company, source=source, url=url, retrieved_at=datetime.now(UTC)
    )
    signal = CompanySignal(
        company=company,
        campaign=campaign,
        source_record=record,
        signal_type="test",
        description="Signal de test",
        evidence_excerpt="Nous utilisons Odoo.",
        evidence_hash="b" * 64,
        rule_id="odoo-usage-explicit",
        confidence=0.8,
        observed_at=datetime.now(UTC),
    )
    with pytest.raises(ValidationError):
        signal.full_clean()
    with pytest.raises(IntegrityError), transaction.atomic():
        signal.save()


def test_signal_rejects_other_company_and_protects_linked_source():
    company = Company.objects.create(name="Entreprise de test")
    other_company = Company.objects.create(name="Autre entreprise")
    campaign = Campaign.objects.create(name="Odoo", segment=Campaign.Segment.ODOO)
    source = DataSource.objects.create(name="Public", source_type="website")
    record = SourceRecord.objects.create(
        company=company,
        source=source,
        url="https://example.test/article",
        retrieved_at=datetime.now(UTC),
    )
    signal = CompanySignal(
        company=other_company,
        campaign=campaign,
        source_record=record,
        signal_type="test",
        description="Signal de test",
        evidence_excerpt="Nous utilisons Odoo.",
        evidence_hash="c" * 64,
        rule_id="odoo-usage-explicit",
        confidence=0.8,
        observed_at=datetime.now(UTC),
    )
    with pytest.raises(ValidationError):
        signal.full_clean()
    with pytest.raises(IntegrityError), transaction.atomic():
        signal.save()

    signal.company = company
    signal.full_clean()
    signal.save()
    with pytest.raises(IntegrityError), transaction.atomic():
        SourceRecord.objects.filter(pk=record.pk).update(company=other_company)
    with pytest.raises(IntegrityError), transaction.atomic():
        SourceRecord.objects.filter(pk=record.pk).update(url="")
    with pytest.raises(IntegrityError), transaction.atomic():
        CompanySignal.objects.filter(pk=signal.pk).update(company=other_company)


def test_source_record_deduplicates_external_ids_per_source():
    first_source = DataSource.objects.create(name="Source 1", source_type="website")
    second_source = DataSource.objects.create(name="Source 2", source_type="website")
    now = datetime.now(UTC)
    SourceRecord.objects.create(
        source=first_source, external_id="123", retrieved_at=now
    )
    with pytest.raises(IntegrityError), transaction.atomic():
        SourceRecord.objects.create(
            source=first_source, external_id="123", retrieved_at=now
        )
    SourceRecord.objects.create(
        source=second_source, external_id="123", retrieved_at=now
    )
    SourceRecord.objects.create(source=first_source, retrieved_at=now)
    SourceRecord.objects.create(source=first_source, retrieved_at=now)


def test_qualification_constraints_are_enforced_by_database():
    company = Company.objects.create(name="Entreprise de test")
    campaign = Campaign.objects.create(name="Odoo", segment=Campaign.Segment.ODOO)
    for fields in ({"score": 101}, {"score": 1, "scoring_version": 0}):
        with pytest.raises(IntegrityError), transaction.atomic():
            Qualification.objects.create(
                company=company,
                campaign=campaign,
                evaluated_at=datetime.now(UTC),
                **fields,
            )
