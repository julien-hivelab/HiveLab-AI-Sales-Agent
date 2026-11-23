from django.urls import path

from apps.api.views import (
    AgentRunListView,
    CampaignListView,
    CompanyDetailView,
    CompanyListView,
    QualificationListView,
)

urlpatterns = [
    path("campaigns/", CampaignListView.as_view(), name="campaign-list"),
    path("companies/", CompanyListView.as_view(), name="company-list"),
    path("companies/<uuid:pk>/", CompanyDetailView.as_view(), name="company-detail"),
    path("qualifications/", QualificationListView.as_view(), name="qualification-list"),
    path("agent-runs/", AgentRunListView.as_view(), name="agent-run-list"),
]
