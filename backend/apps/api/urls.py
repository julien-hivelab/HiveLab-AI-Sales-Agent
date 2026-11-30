from django.urls import path

from apps.api.commercial import (
    DashboardView,
    ProspectDetailView,
    ProspectListView,
    ProspectReviewView,
    SessionView,
)
from apps.api.discovery_control import DiscoveryControlView
from apps.api.odoo import (
    BatchesView,
    BatchView,
    CompanyExportView,
    PreparationRetryView,
    PreparationView,
    PrepareView,
    RetryView,
)
from apps.api.views import (
    AgentRunListView,
    CampaignListView,
    CompanyDetailView,
    CompanyListView,
    QualificationListView,
)

urlpatterns = [
    path("odoo/prepare/", PrepareView.as_view(), name="odoo-prepare"),
    path(
        "odoo/preparations/<uuid:pk>/",
        PreparationView.as_view(),
        name="odoo-preparation",
    ),
    path(
        "odoo/preparations/<uuid:pk>/retry/",
        PreparationRetryView.as_view(),
        name="odoo-preparation-retry",
    ),
    path("odoo/batches/", BatchesView.as_view(), name="odoo-batches"),
    path("odoo/batches/<uuid:pk>/", BatchView.as_view(), name="odoo-batch"),
    path("odoo/batches/<uuid:pk>/retry/", RetryView.as_view(), name="odoo-retry"),
    path("odoo/companies/<uuid:pk>/", CompanyExportView.as_view(), name="odoo-company"),
    path(
        "commercial/discovery/",
        DiscoveryControlView.as_view(),
        name="commercial-discovery",
    ),
    path("commercial/session/", SessionView.as_view(), name="commercial-session"),
    path("commercial/dashboard/", DashboardView.as_view(), name="commercial-dashboard"),
    path(
        "commercial/prospects/", ProspectListView.as_view(), name="commercial-prospects"
    ),
    path(
        "commercial/prospects/<uuid:pk>/",
        ProspectDetailView.as_view(),
        name="commercial-prospect",
    ),
    path(
        "commercial/prospects/<uuid:pk>/reviews/",
        ProspectReviewView.as_view(),
        name="commercial-review",
    ),
    path("campaigns/", CampaignListView.as_view(), name="campaign-list"),
    path("companies/", CompanyListView.as_view(), name="company-list"),
    path("companies/<uuid:pk>/", CompanyDetailView.as_view(), name="company-detail"),
    path("qualifications/", QualificationListView.as_view(), name="qualification-list"),
    path("agent-runs/", AgentRunListView.as_view(), name="agent-run-list"),
]
