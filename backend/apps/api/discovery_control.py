from django.core.paginator import EmptyPage, PageNotAnInteger, Paginator
from django.db import transaction
from django.utils import timezone
from rest_framework import serializers, status
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.api.commercial import CommercialPermission
from apps.audit.models import AgentRun
from apps.audit.orchestration import safe_error
from apps.campaigns.models import Campaign
from apps.discovery.discovery_control import WORKFLOW, _next
from apps.discovery.models import WebsitePilotBudget
from apps.discovery.pilot_limits import lock_website_pilot_budget


class LaunchInput(serializers.Serializer):
    campaigns = serializers.ListField(
        child=serializers.ChoiceField(choices=["retail", "odoo", "industry"]),
        min_length=1,
        max_length=3,
    )
    regions = serializers.ListField(
        child=serializers.ChoiceField(choices=["wallonia", "brussels"]),
        min_length=1,
        max_length=2,
    )
    limit = serializers.IntegerField(min_value=1, max_value=100)
    mode = serializers.ChoiceField(choices=["simulated", "real"])
    selection_profile = serializers.ChoiceField(
        choices=["all", "pilot_100"], default="all"
    )

    def validate(self, attrs):
        if set(self.initial_data) - set(self.fields):
            raise serializers.ValidationError(
                "Unknown launch parameters."
            )
        if attrs["selection_profile"] == "pilot_100" and attrs["limit"] != 100:
            raise serializers.ValidationError(
                {"selection_profile": "The pilot profile requires 100 companies."}
            )
        for field in ("campaigns", "regions"):
            if len(attrs[field]) != len(set(attrs[field])):
                raise serializers.ValidationError(
                    {field: "Duplicate values are not allowed."}
                )
        enabled = set(
            Campaign.objects.filter(
                enabled=True, segment__in=attrs["campaigns"]
            ).values_list("segment", flat=True)
        )
        if enabled != set(attrs["campaigns"]):
            raise serializers.ValidationError(
                {"campaigns": "A selected campaign is disabled."}
            )
        return attrs


def _run_summary(run):
    input_data = run.input_data if isinstance(run.input_data, dict) else {}
    data = run.result_data if isinstance(run.result_data, dict) else {}
    stats = data.get("stats") if isinstance(data.get("stats"), dict) else {}
    started = run.started_at or run.created_at
    end = run.finished_at or timezone.now()
    return {
        "id": str(run.pk),
        "workflow_type": run.workflow_type,
        "created_at": run.created_at,
        "campaigns": input_data.get("campaigns", []),
        "selection_profile": input_data.get("selection_profile", ""),
        "mode": input_data.get("mode")
        or ("simulated" if input_data.get("simulation") else "historical"),
        "status": run.status,
        "current_step": data.get("current_step", ""),
        "selected": data.get("selected", input_data.get("selected_company_count")),
        "processed": data.get("processed", stats.get("companies_selected")),
        "candidates": data.get("candidates", stats.get("candidates_created")),
        "analyses": data.get("analyses", stats.get("analyses_completed")),
        "duration_seconds": max(0, int((end - started).total_seconds())),
        "error": run.error_message,
        "warnings": data.get("warnings", []),
    }


class DiscoveryControlView(APIView):
    permission_classes = [CommercialPermission]

    def get(self, request):
        paginator = Paginator(AgentRun.objects.order_by("-created_at"), 20)
        try:
            page = paginator.page(request.query_params.get("page", 1))
        except (EmptyPage, PageNotAnInteger):
            return Response(
                {"detail": "Invalid page."}, status=status.HTTP_400_BAD_REQUEST
            )
        experiment = (
            AgentRun.objects.filter(
                workflow_type="s2p19_experiment", status=AgentRun.Status.COMPLETED
            )
            .order_by("-created_at")
            .first()
        )
        return Response(
            {
                "campaigns": list(
                    Campaign.objects.filter(enabled=True).values("segment", "name")
                ),
                "runs": [_run_summary(run) for run in page],
                "count": paginator.count,
                "next": page.next_page_number() if page.has_next() else None,
                "previous": page.previous_page_number()
                if page.has_previous()
                else None,
                "experiment": experiment.result_data if experiment else None,
            }
        )

    def post(self, request):
        serializer = LaunchInput(data=request.data)
        serializer.is_valid(raise_exception=True)
        with transaction.atomic():
            if serializer.validated_data["mode"] == "real":
                lock_website_pilot_budget(WebsitePilotBudget.Key.S2_P18)
                if AgentRun.objects.filter(
                    workflow_type=WORKFLOW,
                    input_data__mode="real",
                    status__in=[AgentRun.Status.PENDING, AgentRun.Status.RUNNING],
                ).exists():
                    return Response(
                        {"detail": "A real discovery is already running."},
                        status=status.HTTP_409_CONFLICT,
                    )
            run = AgentRun.objects.create(
                workflow_type=WORKFLOW,
                input_data={
                    **serializer.validated_data,
                    "requested_by": request.user.get_username(),
                },
                result_data={
                    "current_step": "queued",
                    "selected": None,
                    "processed": 0,
                    "candidates": 0,
                    "analyses": 0,
                    "warnings": [],
                },
            )
        try:
            _next(str(run.pk), "select")
        except Exception as exc:
            run.status = AgentRun.Status.FAILED
            run.finished_at = timezone.now()
            run.error_message = safe_error(exc)
            run.save(update_fields=["status", "finished_at", "error_message"])
            return Response(
                {"detail": "Unable to enqueue discovery.", "run_id": str(run.pk)},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        return Response(_run_summary(run), status=status.HTTP_202_ACCEPTED)
