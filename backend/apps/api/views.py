from django.db import DatabaseError, connections
from rest_framework import generics
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.api.serializers import (
    AgentRunSerializer,
    CampaignSerializer,
    CompanySerializer,
    QualificationSerializer,
)
from apps.audit.models import AgentRun
from apps.campaigns.models import Campaign
from apps.companies.models import Company
from apps.qualification.models import Qualification


class HealthCheckView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    def get(self, request):
        try:
            with connections["default"].cursor() as cursor:
                cursor.execute("SELECT 1")
                cursor.fetchone()
        except DatabaseError:
            return Response(
                {"status": "error", "database": "unavailable"},
                status=503,
            )
        return Response({"status": "ok", "database": "ok"})


class CampaignListView(generics.ListAPIView):
    queryset = Campaign.objects.all()
    serializer_class = CampaignSerializer
    filterset_fields = ["segment", "enabled"]
    search_fields = ["name"]
    ordering_fields = ["name", "segment", "created_at"]


class CompanyListView(generics.ListAPIView):
    queryset = Company.objects.filter(is_simulated=False)
    serializer_class = CompanySerializer
    filterset_fields = ["region"]
    search_fields = ["name", "domain", "enterprise_number"]
    ordering_fields = ["name", "created_at", "updated_at"]


class CompanyDetailView(generics.RetrieveAPIView):
    queryset = Company.objects.filter(is_simulated=False)
    serializer_class = CompanySerializer


class QualificationListView(generics.ListAPIView):
    queryset = Qualification.objects.select_related("company", "campaign")
    serializer_class = QualificationSerializer
    filterset_fields = ["status", "campaign", "company"]
    ordering_fields = ["score", "evaluated_at"]


class AgentRunListView(generics.ListAPIView):
    queryset = AgentRun.objects.all()
    serializer_class = AgentRunSerializer
    filterset_fields = ["status", "workflow_type"]
    ordering_fields = ["created_at", "started_at", "finished_at"]
