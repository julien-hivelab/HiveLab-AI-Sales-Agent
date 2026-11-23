import json
from io import StringIO

import pytest
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError as DjangoValidationError
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import IntegrityError, transaction
from django.test import Client, override_settings
from django.urls import reverse
from pydantic import ValidationError as PydanticValidationError

from apps.audit.models import AgentRun
from apps.campaigns.models import Campaign
from apps.companies.models import Company
from apps.discovery.models import (
    EstablishmentUnit,
    SourceRecord,
)
from apps.discovery.providers import (
    SimulatedCompanySource,
    SimulatedWebSearchProvider,
    simulated_companies,
)
from apps.discovery.schemas import (
    CampaignDiscoveryConfig,
    CandidateQuery,
    DiscoveryRegion,
    ProviderPage,
    SearchQuery,
)
from apps.discovery.services import (
    DeduplicationService,
    DiscoveryService,
    build_search_queries,
    get_discovery_config,
    matching_campaigns,
)
from apps.signals.models import CompanySignal

pytestmark = pytest.mark.django_db


def seed_campaigns() -> None:
    call_command("seed_campaigns", verbosity=0)


class StaticCompanySource:
    def __init__(self, companies):
        self.companies = companies

    def discover(self, query):
        offset = int(query.cursor or 0)
        items = self.companies[offset : offset + query.limit]
        next_offset = offset + len(items)
        return ProviderPage(
            items=items,
            next_cursor=(
                str(next_offset) if next_offset < len(self.companies) else None
            ),
            total_estimate=len(self.companies),
        )


class FailingCompanySource:
    def discover(self, query):
        raise RuntimeError("simulated source failure")


def test_seed_campaigns_adds_discovery_defaults_and_preserves_custom_values():
    call_command("seed_campaigns", verbosity=0)
    campaign = Campaign.objects.get(segment=Campaign.Segment.ODOO)
    config = campaign.filters["discovery"]
    assert config["regions"] == ["wallonia", "brussels"]
    assert config["include_keywords"]
    assert config["query_templates"]
    assert config["languages"] == ["fr", "nl", "en"]

    campaign.filters["custom"] = {"owner": "ops"}
    campaign.filters["discovery"]["include_keywords"] = ["custom Odoo phrase"]
    campaign.save(update_fields=["filters"])
    call_command("seed_campaigns", verbosity=0)

    campaign.refresh_from_db()
    assert campaign.filters["custom"] == {"owner": "ops"}
    assert campaign.filters["discovery"]["include_keywords"] == ["custom Odoo phrase"]
    assert Campaign.objects.count() == 3


def test_campaign_discovery_configuration_validation_and_admin_permissions():
    campaign = Campaign(
        name="Invalid Odoo",
        segment=Campaign.Segment.ODOO,
        filters={"discovery": {"regions": ["mars"]}},
    )
    with pytest.raises(DjangoValidationError):
        campaign.full_clean()

    staff_user = get_user_model().objects.create_user(
        username="staff",
        password="test-password",
        is_staff=True,
        is_superuser=True,
    )
    client = Client()
    assert client.get("/admin/campaigns/campaign/").status_code == 302
    client.force_login(staff_user)
    assert client.get("/admin/campaigns/campaign/").status_code == 200

    seed_campaigns()
    campaign = Campaign.objects.get(segment=Campaign.Segment.ODOO)
    response = client.post(
        reverse("admin:campaigns_campaign_change", args=[campaign.pk]),
        {
            "name": campaign.name,
            "segment": campaign.segment,
            "filters": json.dumps(
                {
                    "regions": ["Wallonie", "Bruxelles"],
                    "discovery": {
                        "regions": ["wallonia"],
                        "include_keywords": ["configurable term"],
                    },
                }
            ),
            "scoring_config": "{}",
            "scoring_version": "1",
            "enabled": "on",
            "_save": "Save",
        },
        follow=True,
    )
    assert response.status_code == 200
    campaign.refresh_from_db()
    assert campaign.filters["discovery"]["include_keywords"] == ["configurable term"]


def test_discovery_config_and_search_queries_are_campaign_specific():
    seed_campaigns()
    campaign = Campaign.objects.get(segment=Campaign.Segment.RETAIL)
    config = get_discovery_config(campaign)

    assert config.regions == [
        DiscoveryRegion.WALLONIA,
        DiscoveryRegion.BRUSSELS,
    ]
    assert {"fr", "nl", "en"} == {language.value for language in config.languages}
    queries = build_search_queries(
        campaign,
        config,
        [DiscoveryRegion.BRUSSELS],
    )
    assert queries
    assert all(query.campaign == "retail" for query in queries)
    assert all(query.region == DiscoveryRegion.BRUSSELS for query in queries)

    with pytest.raises(PydanticValidationError):
        CampaignDiscoveryConfig.model_validate(
            {"query_templates": ["{unknown} {keyword}"]}
        )


def test_candidate_dto_normalizes_bce_number_without_dropping_leading_zero():
    candidate = simulated_companies()[0]
    assert candidate.enterprise_number == "0123456749"
    assert candidate.enterprise_number.startswith("0")


def test_simulated_company_source_paginates_and_includes_local_establishments():
    source = SimulatedCompanySource()
    query = CandidateQuery(
        regions=[DiscoveryRegion.WALLONIA, DiscoveryRegion.BRUSSELS],
        limit=2,
    )
    first_page = source.discover(query)
    assert len(first_page.items) == 2
    assert first_page.next_cursor == "2"

    second_page = source.discover(
        query.model_copy(update={"cursor": first_page.next_cursor})
    )
    assert len(second_page.items) == 2
    assert second_page.next_cursor == "4"

    all_candidates = []
    cursor = None
    while True:
        page = source.discover(query.model_copy(update={"cursor": cursor}))
        all_candidates.extend(page.items)
        cursor = page.next_cursor
        if cursor is None:
            break
    assert len(all_candidates) == 6
    assert "sim-company-flanders-brussels-unit" in {
        candidate.external_id for candidate in all_candidates
    }
    assert "sim-company-flanders" not in {
        candidate.external_id for candidate in all_candidates
    }


def test_simulated_search_provider_returns_deterministic_paginated_results():
    provider = SimulatedWebSearchProvider()
    query = SearchQuery(
        campaign="odoo",
        region=DiscoveryRegion.WALLONIA,
        language="fr",
        query='Odoo "wallonia"',
    )
    first = provider.search([query, query], limit=1)
    second = provider.search(
        [query, query],
        limit=1,
        cursor=first.next_cursor,
    )

    assert first.items[0].url == second.items[0].url
    assert first.next_cursor == "1"
    assert second.next_cursor is None
    assert first.items[0].provenance.url == first.items[0].url


def test_matching_campaigns_applies_region_sector_and_keywords():
    seed_campaigns()
    configs = {
        campaign.segment: get_discovery_config(campaign)
        for campaign in Campaign.objects.all()
    }
    candidates = simulated_companies()
    assert matching_campaigns(
        candidates[0],
        [DiscoveryRegion.WALLONIA, DiscoveryRegion.BRUSSELS],
        configs,
    ) == ["odoo"]
    assert (
        matching_campaigns(
            candidates[-1],
            [DiscoveryRegion.WALLONIA, DiscoveryRegion.BRUSSELS],
            configs,
        )
        == []
    )


def test_discover_prospects_dry_run_only_persists_agent_run():
    seed_campaigns()
    output = StringIO()
    before = (
        Company.objects.count(),
        EstablishmentUnit.objects.count(),
        SourceRecord.objects.count(),
        CompanySignal.objects.count(),
    )

    call_command(
        "discover_prospects",
        "--region",
        "wallonia",
        "brussels",
        "--campaign",
        "odoo",
        "retail",
        "industry",
        "--limit",
        "100",
        "--dry-run",
        stdout=output,
    )

    after = (
        Company.objects.count(),
        EstablishmentUnit.objects.count(),
        SourceRecord.objects.count(),
        CompanySignal.objects.count(),
    )
    run = AgentRun.objects.get(workflow_type="prospect_discovery")
    assert before == after == (0, 0, 0, 0)
    assert run.status == AgentRun.Status.COMPLETED
    assert run.result_data["created"] == 0
    assert run.result_data["updated"] == 0
    assert run.result_data["would_create"] == 4
    assert run.result_data["ambiguous"] == 1
    assert run.result_data["duplicates"] == 1
    assert "Discovery run" in output.getvalue()
    assert "Would create: 4" in output.getvalue()


def test_discover_prospects_persists_companies_units_and_is_idempotent():
    seed_campaigns()
    arguments = [
        "--region",
        "wallonia",
        "brussels",
        "--campaign",
        "odoo",
        "retail",
        "industry",
        "--limit",
        "100",
    ]
    first_output = StringIO()
    call_command("discover_prospects", *arguments, stdout=first_output)
    first_run = AgentRun.objects.order_by("-created_at", "-pk").first()
    assert first_run is not None
    assert first_run.result_data["created"] == 4
    assert first_run.result_data["units_created"] == 5
    assert first_run.result_data["rejected"] == 1
    assert first_run.result_data["duplicates"] == 1
    assert Company.objects.count() == 4
    assert EstablishmentUnit.objects.count() == 5
    cross_region_company = Company.objects.get(enterprise_number="0123456947")
    assert cross_region_company.region == "flanders"
    assert cross_region_company.establishment_units.get().region == "brussels"
    assert SourceRecord.objects.count() == 0
    assert CompanySignal.objects.count() == 0

    second_output = StringIO()
    call_command("discover_prospects", *arguments, stdout=second_output)
    second_run = (
        AgentRun.objects.exclude(pk=first_run.pk).order_by("-created_at", "-pk").first()
    )
    assert second_run is not None
    assert second_run.result_data["created"] == 0
    assert second_run.result_data["updated"] == 4
    assert Company.objects.count() == 4
    assert EstablishmentUnit.objects.count() == 5


def test_domain_collision_is_reported_without_automatic_merge():
    seed_campaigns()
    existing = Company.objects.create(
        name="Existing company",
        enterprise_number="0123456749",
        domain="atelier-odoo.example.test",
    )
    candidate = simulated_companies()[3]
    decision = DeduplicationService.identify(candidate)

    assert decision.action == DeduplicationService.AMBIGUOUS
    assert decision.company is None
    assert existing.enterprise_number != candidate.enterprise_number

    _, report = DiscoveryService().run(
        regions=[DiscoveryRegion.WALLONIA],
        campaign_segments=["odoo"],
        limit=10,
        dry_run=False,
        company_source=StaticCompanySource([candidate]),
    )
    assert report["rejected"] == 1
    assert report["ambiguous"] == 1
    assert Company.objects.count() == 1


def test_candidate_without_bce_or_domain_is_rejected_as_ambiguous():
    seed_campaigns()
    candidate = simulated_companies()[0].model_copy(
        update={"enterprise_number": None, "domain": "", "website": None}
    )
    _, report = DiscoveryService().run(
        regions=[DiscoveryRegion.WALLONIA],
        campaign_segments=["odoo"],
        limit=10,
        dry_run=False,
        company_source=StaticCompanySource([candidate]),
    )

    assert report["rejected"] == 1
    assert report["ambiguous"] == 1
    assert report["rejection_reasons"] == {"insufficient_identity": 1}
    assert Company.objects.count() == 0


def test_establishment_unit_identifier_is_a_unique_ten_digit_string():
    company = Company.objects.create(name="Test company")
    unit = EstablishmentUnit(
        company=company,
        establishment_number="0000000001",
        region="wallonia",
    )
    unit.full_clean()
    unit.save()
    assert unit.establishment_number == "0000000001"

    duplicate = EstablishmentUnit(
        company=company,
        establishment_number="0000000001",
        region="wallonia",
    )
    with pytest.raises(DjangoValidationError):
        duplicate.full_clean()

    with pytest.raises(IntegrityError), transaction.atomic():
        EstablishmentUnit.objects.create(
            company=company,
            establishment_number="invalid",
            region="wallonia",
        )


def test_discovery_failure_is_recorded_and_reported():
    seed_campaigns()
    with pytest.raises(RuntimeError, match="simulated source failure"):
        DiscoveryService().run(
            regions=[DiscoveryRegion.WALLONIA],
            campaign_segments=["odoo"],
            limit=10,
            dry_run=True,
            company_source=FailingCompanySource(),
        )

    run = AgentRun.objects.get(workflow_type="prospect_discovery")
    assert run.status == AgentRun.Status.FAILED
    assert "simulated source failure" in run.error_message


@override_settings(DISCOVERY_MAX_COMPANIES=5)
def test_command_rejects_limit_over_configured_cap_and_records_failure():
    seed_campaigns()
    with pytest.raises(CommandError, match="DISCOVERY_MAX_COMPANIES"):
        call_command(
            "discover_prospects",
            "--region",
            "wallonia",
            "--campaign",
            "odoo",
            "--limit",
            "6",
            "--dry-run",
        )
    run = AgentRun.objects.get(workflow_type="prospect_discovery")
    assert run.status == AgentRun.Status.FAILED
