from apps.discovery.management.commands.purge_expired_source_data import (
    Command as SourceDataPurgeCommand,
)


class Command(SourceDataPurgeCommand):
    help = "Compatibility alias for purging all expired source data."
