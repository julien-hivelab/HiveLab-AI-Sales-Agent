import html
from collections.abc import Callable
from urllib.parse import urlsplit

from apps.discovery.safe_http import HttpPageResponse, RobotsDisallowed
from apps.discovery.schemas import (
    CandidateCompany,
    DiscoveryLanguage,
    DiscoveryRegion,
    SearchQuery,
)

_BRUSSELS_POSTAL_CODES = (
    "1000",
    "1020",
    "1030",
    "1040",
    "1050",
    "1060",
    "1070",
    "1080",
    "1081",
    "1082",
    "1083",
    "1090",
    "1120",
    "1130",
    "1140",
    "1150",
    "1160",
    "1170",
    "1180",
    "1190",
    "1200",
    "1210",
)
_WALLONIA_POSTAL_CODE_RANGES = (
    (1300, 1499),
    (4000, 4999),
    (5000, 5680),
    (6000, 6999),
    (7000, 7999),
)
BCE_PILOT_POSTAL_CODE_REGIONS = {
    **{code: DiscoveryRegion.BRUSSELS for code in _BRUSSELS_POSTAL_CODES},
    **{
        f"{code:04d}": DiscoveryRegion.WALLONIA
        for start, end in _WALLONIA_POSTAL_CODE_RANGES
        for code in range(start, end + 1)
    },
}
BCE_PILOT_CAMPAIGNS = ("odoo", "retail", "industry")


def bce_pilot_query_plan(companies: list[CandidateCompany]) -> list[SearchQuery]:
    regions = sorted(
        {company.region for company in companies},
        key=lambda region: region.value,
    )
    return [
        SearchQuery(
            campaign=campaign,
            region=region,
            language=DiscoveryLanguage.ENGLISH,
            query="BCE Open Data declared website",
        )
        for campaign in BCE_PILOT_CAMPAIGNS
        for region in regions
    ]


class BcePilotDryRunWebsiteClient:
    is_simulated = True
    user_agent = "HiveLabEnrichmentBot/1.0"

    def __init__(self, companies: list[CandidateCompany]) -> None:
        self._companies = {
            company.domain.casefold().removeprefix("www."): company
            for company in companies
            if company.domain
        }
        self.simulation_domains = tuple(self._companies)
        self.requests_made = 0

    def get(
        self,
        url: str,
        *,
        authorize_url: Callable[[str], bool] | None = None,
        request_budget_callback: Callable[[], None] | None = None,
    ) -> HttpPageResponse:
        if request_budget_callback is not None:
            request_budget_callback()
        self.requests_made += 1
        parts = urlsplit(url)
        if parts.path == "/robots.txt":
            return HttpPageResponse(
                url=url,
                status_code=404,
                headers={"content-type": "text/plain"},
                body=b"",
            )
        if authorize_url is not None and not authorize_url(url):
            raise RobotsDisallowed("Simulated robots policy denied the page.")

        domain = (parts.hostname or "").casefold().removeprefix("www.")
        company = self._companies.get(domain)
        if company is None:
            raise RobotsDisallowed("No simulated BCE page exists for this domain.")
        name = html.escape(company.name)
        body = (
            "<html><head>"
            f"<title>{name}</title>"
            f'<meta property="og:site_name" content="{name}">'
            "</head><body>"
            f"<h1>{name}</h1>"
            "</body></html>"
        ).encode()
        return HttpPageResponse(
            url=url,
            status_code=200,
            headers={"content-type": "text/html; charset=utf-8"},
            body=body,
        )
