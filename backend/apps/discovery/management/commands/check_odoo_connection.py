from django.core.management.base import BaseCommand, CommandError

from apps.discovery.odoo_service import OdooClient, OdooError


class Command(BaseCommand):
    help = "Check Odoo JSON-2 access with a read-only crm.lead lookup."

    def handle(self, *args, **options):
        try:
            client = OdooClient()
            fields = client.fields("crm.lead")
            if not {"id", "name", "description", "tag_ids"}.issubset(fields):
                raise OdooError("Required Odoo lead fields unavailable.")
            result = client.call(
                "crm.lead", "search_read", {"domain": [], "fields": ["id"], "limit": 1}
            )
            if not isinstance(result, list):
                raise OdooError("Invalid Odoo response.")
        except OdooError as exc:
            raise CommandError(str(exc)) from None
        self.stdout.write("Odoo JSON-2 read-only connection successful.")
