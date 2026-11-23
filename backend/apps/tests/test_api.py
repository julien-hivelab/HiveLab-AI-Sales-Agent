from unittest.mock import patch

import pytest
from django.contrib.auth import get_user_model
from django.db import OperationalError, connections
from django.urls import reverse
from rest_framework.test import APIClient

from apps.campaigns.models import Campaign
from apps.companies.models import Company

pytestmark = pytest.mark.django_db


def test_health_endpoint_is_public_and_checks_database():
    response = APIClient().get(reverse("health"))

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "database": "ok"}


def test_health_endpoint_returns_503_when_database_is_unavailable():
    with patch.object(
        connections["default"], "cursor", side_effect=OperationalError("unavailable")
    ):
        response = APIClient().get(reverse("health"))

    assert response.status_code == 503
    assert response.json() == {"status": "error", "database": "unavailable"}


@pytest.mark.parametrize(
    "url_name",
    [
        "campaign-list",
        "company-list",
        "qualification-list",
        "agent-run-list",
    ],
)
def test_business_endpoints_require_authentication(url_name):
    response = APIClient().get(reverse(url_name))

    assert response.status_code == 403


def test_company_endpoint_is_authenticated_and_paginated():
    user = get_user_model().objects.create_user(username="tester", password="unused")
    Company.objects.bulk_create(
        [Company(name=f"Entreprise {index:02d}") for index in range(25)]
    )
    client = APIClient()
    client.force_authenticate(user=user)

    response = client.get(reverse("company-list"))

    assert response.status_code == 200
    assert response.json()["count"] == 25
    assert len(response.json()["results"]) == 20
    assert response.json()["next"] is not None


def test_campaign_endpoint_supports_filters():
    user = get_user_model().objects.create_user(username="tester", password="unused")
    Campaign.objects.create(name="Odoo", segment=Campaign.Segment.ODOO)
    Campaign.objects.create(name="Retail", segment=Campaign.Segment.RETAIL)
    client = APIClient()
    client.force_authenticate(user=user)

    response = client.get(reverse("campaign-list"), {"segment": "retail"})

    assert response.status_code == 200
    assert response.json()["count"] == 1
    assert response.json()["results"][0]["segment"] == "retail"


def test_company_detail_requires_session_and_rejects_writes():
    company = Company.objects.create(name="Entreprise de test")
    url = reverse("company-detail", kwargs={"pk": company.pk})
    client = APIClient(enforce_csrf_checks=True)
    assert client.get(url).status_code == 403

    get_user_model().objects.create_user(username="tester", password="test-password")
    assert client.login(username="tester", password="test-password")
    assert client.get(url).status_code == 200
    assert client.patch(url, {"name": "Modifiée"}, format="json").status_code == 403
    client = APIClient()
    assert client.login(username="tester", password="test-password")
    assert client.patch(url, {"name": "Modifiée"}, format="json").status_code == 405
    company.refresh_from_db()
    assert company.name == "Entreprise de test"


def test_company_list_does_not_allow_authenticated_creation():
    user = get_user_model().objects.create_user(username="tester", password="unused")
    client = APIClient()
    client.force_authenticate(user=user)
    assert client.post(reverse("company-list"), {"name": "Test"}).status_code == 405
    assert Company.objects.count() == 0
