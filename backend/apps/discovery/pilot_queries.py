from apps.discovery.schemas import (
    DiscoveryLanguage,
    DiscoveryRegion,
    SearchQuery,
)

BRAVE_PILOT_MAX_QUERIES = 6
BRAVE_PILOT_MAX_REQUESTS = 6
BRAVE_PILOT_MAX_RESULTS = 120
BRAVE_PILOT_PAGE_SIZE = 20

BRAVE_PILOT_QUERY_PLAN = (
    SearchQuery(
        campaign="odoo",
        region=DiscoveryRegion.WALLONIA,
        language=DiscoveryLanguage.FRENCH,
        query=(
            "Odoo entreprise recrute développeur interne "
            '("Wallonie" OR "Bruxelles") -consultant -intégrateur'
        ),
    ),
    SearchQuery(
        campaign="odoo",
        region=DiscoveryRegion.BRUSSELS,
        language=DiscoveryLanguage.DUTCH,
        query=(
            "Odoo vacature interne ontwikkelaar bedrijf "
            "(Wallonië OR Brussel) -partner -consultant"
        ),
    ),
    SearchQuery(
        campaign="retail",
        region=DiscoveryRegion.WALLONIA,
        language=DiscoveryLanguage.FRENCH,
        query=(
            "annonce entreprise ouverture nouveau magasin enseigne "
            '("Wallonie" OR "Bruxelles") -emploi -immobilier'
        ),
    ),
    SearchQuery(
        campaign="retail",
        region=DiscoveryRegion.BRUSSELS,
        language=DiscoveryLanguage.DUTCH,
        query=(
            "retail winkelopening nieuwe vestiging onderneming "
            "(Wallonië OR Brussel) (kassasysteem OR POS)"
        ),
    ),
    SearchQuery(
        campaign="industry",
        region=DiscoveryRegion.WALLONIA,
        language=DiscoveryLanguage.FRENCH,
        query=(
            "projet RFID traçabilité production usine entreprise "
            '("Wallonie" OR "Bruxelles") -prestataire -consultant'
        ),
    ),
    SearchQuery(
        campaign="industry",
        region=DiscoveryRegion.BRUSSELS,
        language=DiscoveryLanguage.ENGLISH,
        query=(
            '"manufacturing traceability project" company '
            '("Wallonia" OR "Brussels") RFID -vendor -consultant'
        ),
    ),
)
