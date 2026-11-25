from django.core.management.base import BaseCommand, CommandError

from apps.discovery.pilot_preflight import brave_pilot_preflight


class Command(BaseCommand):
    help = "Check Brave pilot prerequisites without contacting external services."

    def handle(self, *args, **options):
        report = brave_pilot_preflight()
        for check in report["checks"]:
            marker = "PASS" if check["ok"] else "BLOCK"
            self.stdout.write(f"{marker}: {check['name']}: {check['detail']}")
        self.stdout.write(
            f"Approved source policies: {report['source_policies_configured']}"
        )
        usage = report["pilot_usage"]
        self.stdout.write(
            "Pilot budget: "
            f"{usage['request_attempts']}/{usage['request_limit']} request attempts; "
            f"{usage['candidates_retained']}/{usage['candidate_limit']} candidates."
        )
        if not report["ready"]:
            raise CommandError(
                "Brave pilot preflight is blocked; resolve the listed conditions."
            )
        self.stdout.write(self.style.SUCCESS("Brave pilot preflight passed."))
