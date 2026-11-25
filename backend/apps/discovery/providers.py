from datetime import UTC, datetime
from hashlib import sha256
from typing import Protocol

from apps.discovery.schemas import (
    CandidateCompany,
    CandidateEstablishmentUnit,
    CandidateQuery,
    DiscoveryRegion,
    ProviderPage,
    SearchQuery,
    SearchResult,
    SourceProvenance,
)

SIMULATED_RETRIEVED_AT = datetime(2026, 1, 1, tzinfo=UTC)


class CompanySource(Protocol):
    def discover(self, query: CandidateQuery) -> ProviderPage[CandidateCompany]: ...


class WebSearchProvider(Protocol):
    def search(
        self,
        queries: list[SearchQuery],
        *,
        limit: int,
        cursor: str | None = None,
    ) -> ProviderPage[SearchResult]: ...


class WebSearchProviderError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        retry_after: str | None = None,
        quota_headers: dict[str, str] | None = None,
        retryable: bool = False,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.retry_after = retry_after
        self.quota_headers = quota_headers or {}
        self.retryable = (
            retryable
            or status_code == 429
            or (status_code is not None and status_code >= 500)
        )


class BceWebsiteProvider:
    provider_name = "bce-open-data"

    def __init__(self, companies: list[CandidateCompany]) -> None:
        self._companies = tuple(
            company
            for company in companies
            if company.website is not None and company.domain
        )

    def search(
        self,
        queries: list[SearchQuery],
        *,
        limit: int,
        cursor: str | None = None,
    ) -> ProviderPage[SearchResult]:
        if limit < 1:
            raise ValueError("limit must be positive.")
        if cursor is not None:
            raise WebSearchProviderError(
                "The BCE website provider does not support pagination."
            )
        if not queries:
            raise ValueError("At least one search query is required.")

        query_regions = {query.region for query in queries}
        eligible_companies = [
            company for company in self._companies if company.region in query_regions
        ]
        results = [
            SearchResult(
                title="BCE-declared website",
                url=company.website,
                provenance=company.provenance.model_copy(
                    update={
                        "source_key": self.provider_name,
                        "url": company.website,
                        "title": "",
                        "excerpt": "",
                    }
                ),
            )
            for company in eligible_companies[:limit]
        ]
        return ProviderPage[SearchResult](
            items=results,
            total_estimate=len(eligible_companies),
        )


class SimulatedCompanySource:
    provider_name = "simulated"

    def __init__(self, companies: list[CandidateCompany] | None = None) -> None:
        self._companies = (
            list(companies) if companies is not None else simulated_companies()
        )

    def discover(self, query: CandidateQuery) -> ProviderPage[CandidateCompany]:
        candidates = [
            company
            for company in self._companies
            if company.active is not False
            and (
                company.region in query.regions
                or any(
                    unit.region in query.regions and unit.active is not False
                    for unit in company.establishment_units
                )
            )
        ]
        offset = _parse_cursor(query.cursor)
        items = candidates[offset : offset + query.limit]
        next_offset = offset + len(items)
        next_cursor = str(next_offset) if next_offset < len(candidates) else None
        return ProviderPage[CandidateCompany](
            items=items,
            next_cursor=next_cursor,
            total_estimate=len(candidates),
        )


class SimulatedWebSearchProvider:
    provider_name = "simulated"

    def __init__(
        self,
        *,
        results_by_query: dict[str, list[SearchResult]] | None = None,
        empty_queries: set[str] | None = None,
        failures: dict[str, int] | None = None,
        duplicate_results: bool = False,
        max_requests: int | None = None,
    ) -> None:
        self._results_by_query = results_by_query or {}
        self._empty_queries = empty_queries or set()
        self._failures = failures or {}
        self._duplicate_results = duplicate_results
        self._max_requests = max_requests
        self.requests_made = 0
        self.queries_seen: list[SearchQuery] = []

    def search(
        self,
        queries: list[SearchQuery],
        *,
        limit: int,
        cursor: str | None = None,
    ) -> ProviderPage[SearchResult]:
        if limit < 1:
            raise ValueError("limit must be positive.")
        self.requests_made += 1
        if self._max_requests is not None and self.requests_made > self._max_requests:
            raise WebSearchProviderError(
                "Simulated provider request limit exceeded.",
                status_code=429,
            )

        results = []
        for query in queries:
            self.queries_seen.append(query)
            if query.query in self._failures:
                status_code = self._failures[query.query]
                raise WebSearchProviderError(
                    f"Simulated provider error: HTTP {status_code}.",
                    status_code=status_code,
                )
            if query.query in self._empty_queries:
                continue
            query_results = self._results_by_query.get(query.query)
            if query_results is None:
                query_results = [_simulated_search_result(query)]
            results.extend(query_results)
            if self._duplicate_results and query_results:
                results.append(query_results[0])

        offset = _parse_cursor(cursor)
        items = results[offset : offset + limit]
        next_offset = offset + len(items)
        next_cursor = str(next_offset) if next_offset < len(results) else None
        return ProviderPage[SearchResult](
            items=items,
            next_cursor=next_cursor,
            total_estimate=len(results),
            metadata={"provider_requests": self.requests_made},
        )


def simulated_companies() -> list[CandidateCompany]:
    return [
        CandidateCompany(
            external_id="sim-company-odoo",
            name="Ateliers Fictifs Odoo",
            enterprise_number="0123456749",
            domain="atelier-odoo.example.test",
            website="https://atelier-odoo.example.test",
            region=DiscoveryRegion.WALLONIA,
            nace_codes=["62.01"],
            sector_categories=["professional_services"],
            search_text="Odoo ERP migration integration development",
            provenance=_company_provenance("sim-company-odoo"),
            establishment_units=[
                CandidateEstablishmentUnit(
                    establishment_number="2000000001",
                    address="Rue de l'Exemple 1",
                    postal_code="5000",
                    region=DiscoveryRegion.WALLONIA,
                    active=True,
                    nace_codes=["62.01"],
                )
            ],
        ),
        CandidateCompany(
            external_id="sim-company-retail",
            name="Commerce Démo Bruxelles",
            enterprise_number="0123456848",
            domain="commerce-demo.example.test",
            website="https://commerce-demo.example.test",
            region=DiscoveryRegion.BRUSSELS,
            nace_codes=["47.11"],
            sector_categories=["retail"],
            search_text=(
                "opening stores point of sale POS inventory omnichannel e-commerce"
            ),
            provenance=_company_provenance("sim-company-retail"),
            establishment_units=[
                CandidateEstablishmentUnit(
                    establishment_number="2000000002",
                    address="Avenue Démo 2",
                    postal_code="1000",
                    region=DiscoveryRegion.BRUSSELS,
                    active=True,
                    nace_codes=["47.11"],
                ),
                CandidateEstablishmentUnit(
                    establishment_number="2000000003",
                    address="Place Démo 3",
                    postal_code="1030",
                    region=DiscoveryRegion.BRUSSELS,
                    active=None,
                ),
            ],
        ),
        CandidateCompany(
            external_id="sim-company-industry",
            name="Logistique Exemple",
            enterprise_number="0423456765",
            domain="logistique-exemple.example.test",
            website="https://logistique-exemple.example.test",
            region=DiscoveryRegion.WALLONIA,
            nace_codes=["52.10"],
            sector_categories=["logistics", "warehousing"],
            search_text="RFID traceability barcode warehouse manufacturing logistics",
            provenance=_company_provenance("sim-company-industry"),
            establishment_units=[
                CandidateEstablishmentUnit(
                    establishment_number="2000000004",
                    address="Chaussée Exemple 4",
                    postal_code="6900",
                    region=DiscoveryRegion.WALLONIA,
                    active=True,
                    nace_codes=["52.10"],
                )
            ],
        ),
        CandidateCompany(
            external_id="sim-company-domain-ambiguous",
            name="Atelier Odoo - autre société fictive",
            enterprise_number=None,
            domain="atelier-odoo.example.test",
            website="https://atelier-odoo.example.test",
            region=DiscoveryRegion.WALLONIA,
            sector_categories=["professional_services"],
            search_text="Odoo ERP integration",
            provenance=_company_provenance("sim-company-domain-ambiguous"),
        ),
        CandidateCompany(
            external_id="sim-company-duplicate",
            name="Ateliers Fictifs Odoo - résultat en double",
            enterprise_number="0123456749",
            domain="atelier-odoo.example.test",
            website="https://atelier-odoo.example.test",
            region=DiscoveryRegion.WALLONIA,
            sector_categories=["professional_services"],
            search_text="Odoo ERP integration",
            provenance=_company_provenance("sim-company-duplicate"),
        ),
        CandidateCompany(
            external_id="sim-company-flanders-brussels-unit",
            name="Groupe Fictif avec point de vente à Bruxelles",
            enterprise_number="0123456947",
            domain="groupe-fictif.example.test",
            website="https://groupe-fictif.example.test",
            region=DiscoveryRegion.FLANDERS,
            nace_codes=["47.11"],
            sector_categories=["retail"],
            search_text="POS inventory omnichannel",
            provenance=_company_provenance("sim-company-flanders-brussels-unit"),
            establishment_units=[
                CandidateEstablishmentUnit(
                    establishment_number="2000000005",
                    address="Rue Exemple 5",
                    postal_code="1000",
                    region=DiscoveryRegion.BRUSSELS,
                    active=True,
                    nace_codes=["47.11"],
                )
            ],
        ),
        CandidateCompany(
            external_id="sim-company-flanders",
            name="Entreprise Fictive Vlaanderen",
            enterprise_number="0123457046",
            domain="vlaanderen.example.test",
            region=DiscoveryRegion.FLANDERS,
            sector_categories=["retail"],
            search_text="POS inventory",
            provenance=_company_provenance("sim-company-flanders"),
        ),
    ]


def _company_provenance(external_id: str) -> SourceProvenance:
    return SourceProvenance(
        source_key="simulated-company-source",
        external_id=external_id,
        url=f"https://source.example.test/companies/{external_id}",
        title="Donnée de démonstration fictive",
        retrieved_at=SIMULATED_RETRIEVED_AT,
        excerpt="Fait de démonstration généré localement; aucune source réelle.",
    )


def _simulated_search_result(query: SearchQuery) -> SearchResult:
    result_id = sha256(
        f"{query.campaign}|{query.region}|{query.language}|{query.query}".encode()
    ).hexdigest()[:24]
    url = f"https://search.example.test/results/{result_id}"
    provenance = SourceProvenance(
        source_key="simulated-web-search",
        external_id=result_id,
        url=url,
        title=f"Résultat simulé pour {query.campaign}",
        retrieved_at=SIMULATED_RETRIEVED_AT,
        excerpt=f"Résultat fictif de recherche pour : {query.query}",
    )
    return SearchResult(
        title=provenance.title,
        url=url,
        excerpt=provenance.excerpt,
        relevance_score=0.5,
        provenance=provenance,
    )


def _parse_cursor(cursor: str | None) -> int:
    if cursor is None:
        return 0
    try:
        offset = int(cursor)
    except ValueError as exc:
        raise ValueError("Invalid simulated-provider cursor.") from exc
    if offset < 0:
        raise ValueError("Invalid simulated-provider cursor.")
    return offset
