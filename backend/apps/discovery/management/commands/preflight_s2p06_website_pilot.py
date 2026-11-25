from django.core.management.base import BaseCommand, CommandError

from apps.discovery.pilot_preflight import s2p06_website_pilot_preflight


class Command(BaseCommand):
    help = "Check S2-P06 website pilot prerequisites without making HTTP requests."

    def handle(self, *args, **options):
        report = s2p06_website_pilot_preflight()
        for check in report["checks"]:
            marker = "PASS" if check["ok"] else "BLOCK"
            self.stdout.write(f"{marker}: {check['name']}: {check['detail']}")

        self.stdout.write("BCE-declared domains (not verified by website access):")
        for company in report["domains"]:
            terms = (
                "terms reference configured"
                if company["terms_reference_configured"]
                else "terms reference missing"
            )
            self.stdout.write(
                f"- {company['name']} | {company['enterprise_number']} | "
                f"{company['region']} | {company['domain']} | {terms}"
            )

        if not report["ready"]:
            raise CommandError(
                "S2-P06 website pilot preflight is blocked; no site was contacted."
            )
        self.stdout.write(
            self.style.SUCCESS(
                "S2-P06 website pilot preflight passed; no site was contacted."
            )
        )
