import hashlib
import html
import re
import unicodedata
from collections import defaultdict, deque
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass
from datetime import datetime
from email.message import Message
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

from django.conf import settings
from django.db import connection, transaction
from django.utils import timezone

from apps.companies.models import Company
from apps.discovery.bce_csv import BCE_OPEN_DATA_FORMAT
from apps.discovery.models import DataSource, SourceRecord
from apps.discovery.retention import (
    WEBSITE_RETENTION_CATEGORIES,
    WEBSITE_SOURCE_RECORD_CATEGORIES,
    SourceRetentionPolicy,
    get_approved_policy,
    retention_expiry,
)
from apps.discovery.safe_http import (
    HttpPageResponse,
    RobotsDisallowed,
    RobotsPolicy,
    SafeWebsiteHttpClient,
    WebsiteFetchError,
)

WEBSITE_SOURCE_NAME = "Public company websites"
WEBSITE_SOURCE_TYPE = "website"
WEBSITE_LICENSE_INFO = (
    "Public website content. Robots rules are respected but do not grant legal "
    "authorization; site terms and reuse rights must be reviewed separately."
)
SIMULATED_WEBSITE_SOURCE_NAME = "Simulated company websites"
SIMULATED_WEBSITE_SOURCE_TYPE = "simulated_website"
SIMULATED_WEBSITE_LICENSE_INFO = (
    "Deterministic synthetic content; not an external source."
)
FACT_VERIFICATION_STATUS = "unverified"
MAX_FACTS_PER_PAGE = 100
MAX_LINKS_PER_PAGE = 250

EMAIL_RE = re.compile(r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", re.IGNORECASE)
PHONE_RE = re.compile(r"(?<!\w)(?:\+?\d[\d\s()./-]{7,}\d)(?!\w)")
PERSON_TITLE_RE = re.compile(
    r"\b(?:mr|mrs|ms|miss|mme|m(?:me|lle)|dr|dhr|mevr)\.?\s+"
    r"[A-ZÀ-ÖØ-Þ][\wÀ-öø-ÿ'-]+",
    re.IGNORECASE,
)
NAME_PAIR_RE = re.compile(
    r"\b[A-ZÀ-ÖØ-Þ][a-zà-öø-ÿ'-]{1,}\s+[A-ZÀ-ÖØ-Þ][a-zà-öø-ÿ'-]{1,}\b"
)
CAPITALIZED_WORD_RE = re.compile(r"\b[A-ZÀ-ÖØ-Þ][a-zà-öø-ÿ'-]*\b")
SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+|\s*[\r\n]+\s*")

SECTOR_TERMS = (
    "retail",
    "retailer",
    "retailing",
    "commerce de détail",
    "distribution",
    "detailhandel",
    "groothandel",
    "manufacturing",
    "manufacturier",
    "industrie",
    "industrial",
    "industriebedrijf",
    "logistics",
    "logistique",
    "logistiek",
    "warehousing",
    "entrepôt",
    "magazijn",
    "e-commerce",
    "software",
)
PRODUCT_SERVICE_TERMS = (
    "products",
    "product",
    "services",
    "service",
    "solutions",
    "solution",
    "produits",
    "services",
    "solutions",
    "producten",
    "diensten",
    "oplossingen",
    "point of sale",
    "point de vente",
    "kassasysteem",
    "ERP",
    "inventory management",
    "gestion de stock",
    "voorraadbeheer",
    "menuiserie",
    "jouets",
    "jeux",
    "vêtements",
    "mobilier",
    "outillage",
    "matériaux",
    "fabricant",
    "grossiste",
    "distributeur",
)
TECHNOLOGY_TERMS = (
    "Odoo",
    "SAP",
    "RFID",
    "barcode",
    "barcodes",
    "code-barres",
    "codes-barres",
    "POS",
    "Shopify",
    "Magento",
    "WooCommerce",
    "Microsoft Dynamics",
    "Dynamics 365",
)
RECRUITMENT_TERMS = (
    "careers",
    "career",
    "jobs",
    "job opening",
    "recruitment",
    "vacancies",
    "vacature",
    "vacatures",
    "recrutement",
    "offre d'emploi",
    "offres d'emploi",
    "emploi",
)
OPERATIONS_TERMS = (
    "production",
    "manufacturing",
    "fabrication",
    "logistics",
    "logistique",
    "logistiek",
    "warehouse",
    "warehousing",
    "entrepôt",
    "magazijn",
    "supply chain",
    "traçabilité",
    "traceability",
    "traceerbaarheid",
    "inventory",
    "stock",
    "voorraad",
    "storage",
    "stockage",
    "distribution",
    "livraison",
    "atelier",
    "assemblage",
)
LOCATION_TERMS = (
    "Wallonia",
    "Wallonie",
    "Brussels",
    "Bruxelles",
    "Liège",
    "Namur",
    "Charleroi",
    "Mons",
    "Wavre",
    "Arlon",
    "Antwerp",
    "Anvers",
    "Gent",
    "Gand",
    "Leuven",
    "Louvain",
    "Hasselt",
)
FACT_TERM_GROUPS = {
    "sector": SECTOR_TERMS,
    "product_service": PRODUCT_SERVICE_TERMS,
    "technology_mention": TECHNOLOGY_TERMS,
    "recruitment": RECRUITMENT_TERMS,
    "operations": OPERATIONS_TERMS,
    "location": LOCATION_TERMS,
    "establishment": (
        "magasin",
        "magasins",
        "point de vente",
        "boutique",
        "showroom",
        "établissement",
        "winkel",
    ),
    "sales_channel": (
        "vente en ligne",
        "commander en ligne",
        "boutique en ligne",
        "e-commerce",
        "ecommerce",
        "webshop",
        "online shop",
        "b2b",
        "b2c",
        "professionnels",
        "particuliers",
    ),
    "business_event": (
        "new store",
        "opening a store",
        "store opening",
        "new location",
        "ouverture de magasin",
        "nouveau magasin",
        "ouverture d'un magasin",
        "nieuwe winkel",
        "winkelopening",
        "nieuwe vestiging",
        "new warehouse",
        "nouvel entrepôt",
        "nieuw magazijn",
        "multiple stores",
        "multiple locations",
        "several stores",
        "plusieurs magasins",
        "plusieurs sites",
        "meerdere winkels",
        "verschillende vestigingen",
        "e-commerce",
        "expansion",
        "uitbreiding",
    ),
}
SAFE_STARTER_WORDS = {
    "a",
    "about",
    "an",
    "at",
    "by",
    "discover",
    "for",
    "from",
    "in",
    "la",
    "le",
    "les",
    "nos",
    "notre",
    "nous",
    "on",
    "onze",
    "our",
    "the",
    "this",
    "these",
    "we",
    "welcome",
    "welkom",
    "wij",
    "work",
    "you",
}
SAFE_PROPER_WORDS = (
    SAFE_STARTER_WORDS
    | {
        word.casefold()
        for terms in FACT_TERM_GROUPS.values()
        for term in terms
        for word in term.split()
    }
    | {
        "about",
        "home",
        "new",
        "technology",
    }
)
PAGE_TYPE_TERMS = {
    "recruitment": ("career", "job", "recruit", "vacature", "emploi"),
    "about": ("about", "a-propos", "apropos", "over-ons", "entreprise"),
    "products_services": ("product", "service", "solution", "offre"),
    "locations": ("location", "locations", "store", "stores", "implantation"),
    "technology": ("technology", "technologie", "tech"),
    "operations": ("production", "manufacturing", "logistics", "warehouse"),
    "news_projects": (
        "news",
        "actualite",
        "nieuws",
        "project",
        "projet",
        "realisatie",
        "case-study",
    ),
}
SKIPPED_PATH_TERMS = (
    "contact",
    "team",
    "people",
    "staff",
    "management",
    "privacy",
    "cookie",
    "legal",
    "imprint",
)


@dataclass(frozen=True)
class EnrichmentFact:
    company_id: str
    category: str
    value: str
    source_url: str
    excerpt: str
    verification_status: str = FACT_VERIFICATION_STATUS


@dataclass(frozen=True)
class CompanyEnrichmentReport:
    facts: tuple[EnrichmentFact, ...]
    stats: dict[str, object]
    errors: tuple[dict[str, object], ...]


@dataclass(frozen=True)
class ParsedWebsitePage:
    title: str
    description: str
    text: str
    links: tuple[str, ...]
    published_at: str | None
    site_name: str = ""


@dataclass(frozen=True)
class DiscoveredPageInspection:
    url: str
    title: str
    site_name: str
    description: str
    page_text: str
    published_at: str | None
    retrieved_at: datetime
    content_hash: str
    facts: tuple[EnrichmentFact, ...]
    redirect_count: int
    links: tuple[str, ...]
    http_status: int


class SimulatedDiscoveredWebsiteClient:
    is_simulated = True
    user_agent = "HiveLabDiscoverySimulation/1.0"

    def __init__(self) -> None:
        self.requests_made = 0

    def get(self, url, *, authorize_url=None) -> HttpPageResponse:
        self.requests_made += 1
        if urlsplit(url).path.casefold() == "/robots.txt":
            return HttpPageResponse(
                url=url,
                status_code=404,
                headers={"content-type": "text/plain"},
                body=b"",
            )
        if not _domain_key(url).endswith(".example.test"):
            raise WebsiteFetchError("Simulation is limited to .example.test domains.")
        if authorize_url is not None and not authorize_url(url):
            raise RobotsDisallowed("robots.txt disallows this URL.")

        body = (
            b"<!doctype html><html><head><title>Demo Company</title>"
            b'<meta property="og:site_name" content="Demo Company">'
            b'<meta name="article:published_time" content="2026-01-01">'
            b"</head><body><main>"
            b"<p>We are opening a new store next month in Wallonia.</p>"
            b"<p>We are hiring an Odoo developer in Wallonia.</p>"
            b"<p>We are implementing an RFID tracking system in our "
            b"warehouse in Wallonia.</p>"
            b"</main></body></html>"
        )
        return HttpPageResponse(
            url=url,
            status_code=200,
            headers={"content-type": "text/html; charset=utf-8"},
            body=body,
        )


class SimulatedWebsiteClient:
    is_simulated = True
    user_agent = "HiveLabSimulation/1.0"

    def __init__(self, company: Company) -> None:
        self.company = company
        self.requests_made = 0

    def get(
        self,
        url: str,
        *,
        authorize_url: Callable[[str], bool] | None = None,
    ) -> HttpPageResponse:
        self.requests_made += 1
        parts = urlsplit(url)
        if parts.path.casefold() == "/robots.txt":
            return HttpPageResponse(
                url=url,
                status_code=404,
                headers={"content-type": "text/plain"},
                body=b"",
            )
        if authorize_url is not None and not authorize_url(url):
            raise RobotsDisallowed("robots.txt disallows this URL.")

        statement = _simulated_company_statement(self.company)
        body = (
            "<!doctype html><html><head>"
            f"<title>{html.escape(self.company.name)}</title>"
            '<meta name="description" content="Synthetic company profile">'
            '<meta name="article:published_time" content="2026-01-01">'
            "</head><body>"
            f"<main><p>{html.escape(statement)}</p></main>"
            "</body></html>"
        ).encode()
        return HttpPageResponse(
            url=url,
            status_code=200,
            headers={"content-type": "text/html; charset=utf-8"},
            body=body,
        )


def _simulated_company_statement(company: Company) -> str:
    nace_codes = company.nace_codes if isinstance(company.nace_codes, list) else []
    normalized_codes = [str(code) for code in nace_codes]
    if any(code.startswith("62") for code in normalized_codes):
        return "We use Odoo to manage our production."
    if any(code.startswith("47") for code in normalized_codes):
        return "We are opening a new store next month."
    if any(code.startswith(("52", "28", "10")) for code in normalized_codes):
        return "We are implementing an RFID tracking system in our warehouse."
    return "Our company provides business services."


class _VisibleTextParser(HTMLParser):
    _ignored_tags = {
        "script",
        "style",
        "noscript",
        "svg",
        "iframe",
        "form",
        "textarea",
        "button",
        "template",
    }
    _block_tags = {
        "article",
        "blockquote",
        "br",
        "dd",
        "div",
        "dl",
        "dt",
        "figcaption",
        "figure",
        "footer",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "header",
        "li",
        "main",
        "ol",
        "p",
        "section",
        "td",
        "th",
        "tr",
        "ul",
    }

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.title_parts: list[str] = []
        self.text_parts: list[str] = []
        self.metadata: dict[str, str] = {}
        self.links: list[str] = []
        self._ignored_stack: list[str] = []
        self._hidden_root: str | None = None
        self._hidden_depth = 0
        self._in_title = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {key.casefold(): value or "" for key, value in attrs}
        if self._hidden_root is not None:
            if tag == self._hidden_root:
                self._hidden_depth += 1
            return
        if tag in self._ignored_tags:
            self._ignored_stack.append(tag)
            return
        if self._ignored_stack:
            return
        if "hidden" in values or values.get("aria-hidden", "").casefold() == "true":
            self._hidden_root = tag
            self._hidden_depth += 1
            return
        if tag in self._block_tags:
            self.text_parts.append("\n")
        if tag == "title":
            self._in_title = True
        elif tag == "meta":
            key = (
                values.get("name", "").casefold()
                or values.get("property", "").casefold()
                or values.get("itemprop", "").casefold()
            )
            if key in {
                "description",
                "og:description",
                "og:title",
                "og:site_name",
                "article:published_time",
                "og:updated_time",
                "datepublished",
                "published_time",
                "publish-date",
                "date",
            }:
                self.metadata[key] = values.get("content", "")
        elif tag == "a" and len(self.links) < MAX_LINKS_PER_PAGE:
            href = values.get("href", "").strip()
            if href:
                self.links.append(href)

    def handle_endtag(self, tag: str) -> None:
        if self._hidden_root is not None:
            if tag == self._hidden_root:
                self._hidden_depth -= 1
                if self._hidden_depth == 0:
                    self._hidden_root = None
            return
        if self._ignored_stack:
            if tag in self._ignored_stack:
                last_index = (
                    len(self._ignored_stack) - 1 - self._ignored_stack[::-1].index(tag)
                )
                del self._ignored_stack[last_index:]
            return
        if tag in self._block_tags:
            self.text_parts.append("\n")
        if tag == "title":
            self._in_title = False

    def handle_data(self, data: str) -> None:
        if self._ignored_stack or self._hidden_depth:
            return
        if self._in_title:
            self.title_parts.append(data)
        else:
            self.text_parts.append(data)


def parse_website_page(response: HttpPageResponse) -> ParsedWebsitePage:
    content_type = Message()
    content_type["content-type"] = response.headers.get("content-type", "")
    charset = content_type.get_content_charset() or "utf-8"
    try:
        html = response.body.decode(charset, errors="replace")
    except LookupError:
        html = response.body.decode("utf-8", errors="replace")

    parser = _VisibleTextParser()
    parser.feed(html)
    parser.close()

    title = _clean_text(
        " ".join(parser.title_parts)
        or parser.metadata.get("og:title", "")
        or parser.metadata.get("og:site_name", "")
    )
    description = _clean_text(
        parser.metadata.get("description", "")
        or parser.metadata.get("og:description", "")
    )
    text = _clean_page_text(" ".join(parser.text_parts))
    links = []
    for href in parser.links:
        absolute = urljoin(response.url, href)
        try:
            canonical = _normalize_link(absolute, response.url)
        except ValueError:
            continue
        if canonical not in links:
            links.append(canonical)
    return ParsedWebsitePage(
        title=title[:500],
        description=description[:2000],
        text=text[:1_000_000],
        links=tuple(links),
        published_at=(
            parser.metadata.get("article:published_time")
            or parser.metadata.get("datepublished")
            or parser.metadata.get("published_time")
            or parser.metadata.get("publish-date")
            or parser.metadata.get("date")
        ),
        site_name=_clean_text(parser.metadata.get("og:site_name", ""))[:255],
    )


class DiscoveredPageEnrichment:
    def inspect(
        self,
        url: str,
        *,
        client: SafeWebsiteHttpClient | None = None,
        simulation: bool = False,
        local_prototype: bool = False,
        page_budget_callback: Callable[[], None] | None = None,
        request_budget_callback: Callable[[], None] | None = None,
        robots_policy: RobotsPolicy | None = None,
    ) -> DiscoveredPageInspection:
        if local_prototype and not settings.DEBUG:
            raise WebsiteFetchError(
                "Local prototype page fetching is allowed only in DEBUG mode."
            )
        if not simulation:
            if not settings.DISCOVERY_ORIGINAL_PAGE_FETCH_ENABLED:
                raise WebsiteFetchError(
                    "Original-page discovery is disabled; enable it explicitly."
                )
            if page_budget_callback is None or request_budget_callback is None:
                raise WebsiteFetchError(
                    "Original-page discovery requires reserved pilot quotas."
                )
            get_approved_policy(
                "website",
                WEBSITE_RETENTION_CATEGORIES,
            )

        try:
            normalized_url = _normalize_link(url, url)
        except ValueError as exc:
            raise WebsiteFetchError("Discovered URL is not safe to fetch.") from exc
        domain = _domain_key(normalized_url)

        if simulation:
            simulated_domains = {
                _normalize_domain(value)
                for value in getattr(client, "simulation_domains", ())
            }
            if not domain.endswith(".example.test") and domain not in simulated_domains:
                raise WebsiteFetchError(
                    "Simulated page inspection is limited to explicitly declared "
                    "simulation domains."
                )
            if client is None:
                client = SimulatedDiscoveredWebsiteClient()
            if not getattr(client, "is_simulated", False):
                raise ValueError("Simulation requires a simulated HTTP client.")
        else:
            allowed_domains = {
                _normalize_domain(value)
                for value in settings.WEBSITE_ENRICHMENT_ALLOWED_DOMAINS
            }
            if not _is_domain_admitted(domain, allowed_domains):
                raise WebsiteFetchError(
                    "Website domain is not admitted by the approved policy."
                )
            if (
                not local_prototype
                and not settings.WEBSITE_TERMS_APPROVAL_REFERENCES.get(domain)
            ):
                raise WebsiteFetchError(
                    "Website terms approval is not configured for this domain."
                )
            if client is None:
                client = SafeWebsiteHttpClient(
                    connect_timeout=settings.WEBSITE_ENRICHMENT_CONNECT_TIMEOUT,
                    read_timeout=settings.WEBSITE_ENRICHMENT_READ_TIMEOUT,
                    max_response_bytes=settings.WEBSITE_ENRICHMENT_MAX_RESPONSE_BYTES,
                    max_decompressed_bytes=(
                        settings.WEBSITE_ENRICHMENT_MAX_DECOMPRESSED_BYTES
                    ),
                    max_redirects=settings.WEBSITE_ENRICHMENT_MAX_REDIRECTS,
                    user_agent=settings.WEBSITE_ENRICHMENT_USER_AGENT,
                )

        if page_budget_callback is not None:
            page_budget_callback()

        robots = robots_policy or RobotsPolicy(
            client,
            request_budget_callback=request_budget_callback,
        )
        if request_budget_callback is None:
            response = client.get(normalized_url, authorize_url=robots.allows)
        else:
            response = client.get(
                normalized_url,
                authorize_url=robots.allows,
                request_budget_callback=request_budget_callback,
            )
        if response.status_code != 200:
            raise WebsiteFetchError(
                f"Original page returned HTTP {response.status_code}.",
                status_code=response.status_code,
                retry_after=response.headers.get("retry-after"),
            )
        content_type = response.headers.get("content-type", "").casefold()
        if (
            "text/html" not in content_type
            and "application/xhtml+xml" not in content_type
        ):
            raise WebsiteFetchError("Original page is not HTML.")

        page = parse_website_page(response)
        company_name = page.site_name or _company_name_from_title(page.title)
        facts = tuple(
            extract_website_facts(
                page,
                response.url,
                company_name=company_name,
            )
        )
        redirect_count = response.redirects
        return DiscoveredPageInspection(
            url=response.url,
            title=page.title,
            site_name=page.site_name,
            description=page.description,
            page_text=page.text,
            published_at=page.published_at,
            retrieved_at=timezone.now(),
            content_hash=hashlib.sha256(response.body).hexdigest(),
            facts=facts,
            redirect_count=redirect_count,
            links=page.links,
            http_status=response.status_code,
        )


class CompanyEnrichmentService:
    def enrich(
        self,
        companies: Iterable[Company],
        *,
        client: SafeWebsiteHttpClient | None = None,
        max_pages_per_domain: int | None = None,
        simulation: bool = False,
        dry_run: bool = False,
        page_budget_callback: Callable[[], None] | None = None,
        request_budget_callback: Callable[[], None] | None = None,
    ) -> CompanyEnrichmentReport:
        if simulation and (
            client is None or not getattr(client, "is_simulated", False)
        ):
            raise ValueError("Simulation requires an explicit simulated HTTP client.")
        if not simulation and not settings.WEBSITE_ENRICHMENT_ENABLED:
            raise WebsiteFetchError(
                "Website enrichment is disabled; enable it explicitly."
            )
        retention_policy = None
        if not simulation:
            retention_policy = get_approved_policy(
                "website",
                WEBSITE_RETENTION_CATEGORIES,
            )
        if client is None:
            client = SafeWebsiteHttpClient(
                connect_timeout=settings.WEBSITE_ENRICHMENT_CONNECT_TIMEOUT,
                read_timeout=settings.WEBSITE_ENRICHMENT_READ_TIMEOUT,
                max_response_bytes=settings.WEBSITE_ENRICHMENT_MAX_RESPONSE_BYTES,
                max_decompressed_bytes=(
                    settings.WEBSITE_ENRICHMENT_MAX_DECOMPRESSED_BYTES
                ),
                max_redirects=settings.WEBSITE_ENRICHMENT_MAX_REDIRECTS,
                user_agent=settings.WEBSITE_ENRICHMENT_USER_AGENT,
            )
        page_limit = (
            settings.WEBSITE_ENRICHMENT_MAX_PAGES_PER_DOMAIN
            if max_pages_per_domain is None
            else max_pages_per_domain
        )
        if page_limit < 1:
            raise ValueError("max_pages_per_domain must be positive.")

        robots = RobotsPolicy(
            client,
            request_budget_callback=request_budget_callback,
        )
        allowed_domains = {
            _normalize_domain(domain)
            for domain in settings.WEBSITE_ENRICHMENT_ALLOWED_DOMAINS
        }
        stats: dict[str, object] = {
            "companies_read": 0,
            "companies_without_website": 0,
            "pages_attempted": 0,
            "pages_fetched": 0,
            "duplicate_pages": 0,
            "robots_denied": 0,
            "domain_page_limit_reached": 0,
            "records_created": 0,
            "records_updated": 0,
            "records_unchanged": 0,
            "records_would_create": 0,
            "facts_extracted": 0,
        }
        errors: list[dict[str, object]] = []
        facts: list[EnrichmentFact] = []
        fact_keys: set[tuple[str, str, str, str]] = set()
        page_counts: dict[str, int] = defaultdict(int)
        page_cache: dict[str, tuple[HttpPageResponse, ParsedWebsitePage]] = {}
        data_source: DataSource | None = None

        for company in companies:
            stats["companies_read"] = int(stats["companies_read"]) + 1
            if not company.website:
                stats["companies_without_website"] = (
                    int(stats["companies_without_website"]) + 1
                )
                continue
            try:
                start_url = _normalize_link(str(company.website), str(company.website))
            except ValueError as exc:
                self._record_error(errors, company, str(company.website), exc)
                continue
            domain = _domain_key(start_url)
            if simulation:
                if not domain.endswith(".example.test"):
                    self._record_error(
                        errors,
                        company,
                        start_url,
                        WebsiteFetchError(
                            "Simulated enrichment is limited to .example.test domains."
                        ),
                    )
                    continue
            elif domain not in allowed_domains:
                self._record_error(
                    errors,
                    company,
                    start_url,
                    WebsiteFetchError("Website domain is not explicitly allow-listed."),
                )
                continue
            elif not settings.WEBSITE_TERMS_APPROVAL_REFERENCES.get(domain):
                self._record_error(
                    errors,
                    company,
                    start_url,
                    WebsiteFetchError(
                        "Website terms approval is not configured for this domain."
                    ),
                )
                continue
            if data_source is None and not dry_run:
                data_source = get_website_data_source(simulation=simulation)

            pending = deque([start_url])
            visited: set[str] = set()
            while pending:
                requested_url = pending.popleft()
                if requested_url in visited or _is_skipped_path(requested_url):
                    continue
                visited.add(requested_url)

                cached_page = page_cache.get(requested_url)
                if cached_page is not None:
                    response, parsed = cached_page
                    stats["duplicate_pages"] = int(stats["duplicate_pages"]) + 1
                    page_facts = extract_company_facts(company, parsed, response.url)
                    if data_source is not None and not dry_run:
                        status = _persist_page(
                            data_source,
                            company,
                            response,
                            parsed,
                            page_facts,
                            simulation=simulation,
                            retention_policy=retention_policy,
                        )
                        self._count_record_status(stats, status)
                    elif dry_run:
                        stats["records_would_create"] = (
                            int(stats["records_would_create"]) + 1
                        )
                    self._append_facts(facts, fact_keys, page_facts)
                    if settings.WEBSITE_RECURSIVE_CRAWL_ENABLED:
                        pending.extend(
                            link
                            for link in parsed.links
                            if _domain_key(link) == domain and link not in visited
                        )
                    continue

                if page_counts[domain] >= page_limit:
                    stats["domain_page_limit_reached"] = (
                        int(stats["domain_page_limit_reached"]) + 1
                    )
                    break

                page_counts[domain] += 1
                stats["pages_attempted"] = int(stats["pages_attempted"]) + 1
                if page_budget_callback is not None:
                    page_budget_callback()
                try:
                    if request_budget_callback is None:
                        response = client.get(
                            requested_url,
                            authorize_url=robots.allows,
                        )
                    else:
                        response = client.get(
                            requested_url,
                            authorize_url=robots.allows,
                            request_budget_callback=request_budget_callback,
                        )
                except RobotsDisallowed as exc:
                    stats["robots_denied"] = int(stats["robots_denied"]) + 1
                    self._record_error(errors, company, requested_url, exc)
                    continue
                except WebsiteFetchError as exc:
                    self._record_error(errors, company, requested_url, exc)
                    continue

                if response.status_code != 200:
                    retry_after = response.headers.get("retry-after")
                    self._record_error(
                        errors,
                        company,
                        response.url,
                        WebsiteFetchError(
                            f"Website returned HTTP {response.status_code}.",
                            status_code=response.status_code,
                            retry_after=retry_after,
                        ),
                    )
                    continue
                if not _is_html(response.headers.get("content-type", "")):
                    self._record_error(
                        errors,
                        company,
                        response.url,
                        WebsiteFetchError("Website response is not HTML."),
                    )
                    continue

                parsed = parse_website_page(response)
                page_cache[requested_url] = (response, parsed)
                page_cache[response.url] = (response, parsed)
                stats["pages_fetched"] = int(stats["pages_fetched"]) + 1
                page_facts = extract_company_facts(company, parsed, response.url)
                if data_source is not None and not dry_run:
                    status = _persist_page(
                        data_source,
                        company,
                        response,
                        parsed,
                        page_facts,
                        simulation=simulation,
                        retention_policy=retention_policy,
                    )
                    self._count_record_status(stats, status)
                elif dry_run:
                    stats["records_would_create"] = (
                        int(stats["records_would_create"]) + 1
                    )
                self._append_facts(facts, fact_keys, page_facts)

                if settings.WEBSITE_RECURSIVE_CRAWL_ENABLED:
                    internal_links = [
                        link
                        for link in parsed.links
                        if _domain_key(link) == domain
                        and not _is_skipped_path(link)
                        and link not in visited
                    ]
                    internal_links.sort(key=lambda link: _page_priority(link))
                    pending.extend(internal_links)

        stats["facts_extracted"] = len(facts)
        stats["robots_requests"] = robots.requests_made
        stats["http_requests"] = client.requests_made
        return CompanyEnrichmentReport(
            facts=tuple(facts),
            stats=stats,
            errors=tuple(errors),
        )

    @staticmethod
    def _record_error(
        errors: list[dict[str, object]],
        company: Company,
        url: str,
        error: Exception,
    ) -> None:
        error_data: dict[str, object] = {
            "company_id": str(company.pk),
            "url": _strip_query_and_fragment(url),
            "message": str(error),
        }
        if isinstance(error, WebsiteFetchError):
            error_data["status_code"] = error.status_code
            error_data["retry_after"] = error.retry_after
            error_data["retryable"] = error.retryable
        errors.append(error_data)

    @staticmethod
    def _count_record_status(stats: dict[str, object], status: str) -> None:
        key = f"records_{status}"
        stats[key] = int(stats[key]) + 1

    @staticmethod
    def _append_facts(
        facts: list[EnrichmentFact],
        seen: set[tuple[str, str, str, str]],
        new_facts: list[EnrichmentFact],
    ) -> None:
        for fact in new_facts:
            key = (
                fact.company_id,
                fact.source_url,
                fact.category,
                fact.value.casefold(),
            )
            if key not in seen:
                seen.add(key)
                facts.append(fact)


def extract_company_facts(
    company: Company,
    page: ParsedWebsitePage,
    source_url: str,
) -> list[EnrichmentFact]:
    return extract_website_facts(
        page,
        source_url,
        company_name=company.name,
        company_id=str(company.pk),
    )


def extract_website_facts(
    page: ParsedWebsitePage,
    source_url: str,
    *,
    company_name: str = "",
    company_id: str = "",
) -> list[EnrichmentFact]:
    facts: list[EnrichmentFact] = []
    combined_text = "\n".join(
        text for text in (page.title, page.description, page.text) if text
    )
    sentences = [
        _clean_text(sentence)
        for sentence in SENTENCE_SPLIT_RE.split(combined_text)
        if sentence.strip()
    ]
    seen: set[tuple[str, str, str]] = set()

    for sentence in sentences:
        if not _safe_factual_sentence(sentence, company_name):
            continue
        if (
            company_name
            and _contains_term(page.title, company_name)
            and _contains_term(sentence, company_name)
        ):
            _add_fact(
                facts,
                seen,
                company_id,
                "company_name",
                company_name,
                source_url,
                sentence,
            )
        for category, terms in FACT_TERM_GROUPS.items():
            for term in terms:
                if _contains_term(sentence, term):
                    _add_fact(
                        facts,
                        seen,
                        company_id,
                        category,
                        term,
                        source_url,
                        sentence,
                    )
                    if len(facts) >= MAX_FACTS_PER_PAGE:
                        return facts
    return facts


def _add_fact(
    facts: list[EnrichmentFact],
    seen: set[tuple[str, str, str]],
    company_id: str,
    category: str,
    value: str,
    source_url: str,
    excerpt: str,
) -> None:
    key = (category, value.casefold(), excerpt.casefold())
    if key in seen:
        return
    seen.add(key)
    facts.append(
        EnrichmentFact(
            company_id=company_id,
            category=category,
            value=value,
            source_url=source_url,
            excerpt=excerpt[:500],
        )
    )


def _safe_factual_sentence(sentence: str, company_name: str) -> bool:
    if EMAIL_RE.search(sentence) or PERSON_TITLE_RE.search(sentence):
        return False
    if any(character.isdigit() for character in sentence):
        digits = sum(character.isdigit() for character in sentence)
        if digits >= 8 and PHONE_RE.search(sentence):
            return False
    without_company_name = sentence
    if company_name:
        without_company_name = re.sub(
            re.escape(company_name),
            "",
            without_company_name,
            flags=re.IGNORECASE,
        )
    if NAME_PAIR_RE.search(without_company_name):
        return False
    capitalized_words = CAPITALIZED_WORD_RE.findall(without_company_name)
    if any(word.casefold() not in SAFE_PROPER_WORDS for word in capitalized_words):
        return False
    first_word = re.match(
        r"[A-Za-zÀ-ÖØ-öø-ÿ'-]+",
        without_company_name.strip(),
    )
    return (
        first_word is None
        or first_word.group(0).casefold() in SAFE_STARTER_WORDS
        or first_word.group(0).casefold() in SAFE_PROPER_WORDS
    )


def _contains_term(text: str, term: str) -> bool:
    normalized_text = unicodedata.normalize("NFKC", text).casefold()
    normalized_term = unicodedata.normalize("NFKC", term).casefold().strip()
    if not normalized_term:
        return False
    if " " in normalized_term:
        return normalized_term in normalized_text
    return (
        re.search(rf"(?<!\w){re.escape(normalized_term)}(?!\w)", normalized_text)
        is not None
    )


def get_website_data_source(*, simulation: bool = False) -> DataSource:
    name = SIMULATED_WEBSITE_SOURCE_NAME if simulation else WEBSITE_SOURCE_NAME
    source_type = SIMULATED_WEBSITE_SOURCE_TYPE if simulation else WEBSITE_SOURCE_TYPE
    license_info = (
        SIMULATED_WEBSITE_LICENSE_INFO if simulation else WEBSITE_LICENSE_INFO
    )
    with transaction.atomic():
        if connection.vendor == "postgresql":
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                    [f"website-data-source:{source_type}:{name}"],
                )
        source, _ = DataSource.objects.get_or_create(
            name=name,
            source_type=source_type,
            defaults={"license_info": license_info},
        )
    if not source.enabled:
        raise WebsiteFetchError("The website DataSource is disabled.")
    return source


def _persist_page(
    source: DataSource,
    company: Company,
    response: HttpPageResponse,
    page: ParsedWebsitePage,
    facts: list[EnrichmentFact],
    *,
    simulation: bool = False,
    retention_policy: SourceRetentionPolicy | None = None,
) -> str:
    content_hash = hashlib.sha256(response.body).hexdigest()
    title = _safe_title(page.title, company.name)
    excerpt = " ".join(dict.fromkeys(fact.excerpt for fact in facts))[:1000]
    page_type = _page_type(response.url)
    retrieved_at = timezone.now()
    retention_expires_at = None
    if not simulation:
        if retention_policy is None:
            raise WebsiteFetchError(
                "Website persistence requires an approved retention policy."
            )
        retention_expires_at = retention_expiry(
            retention_policy,
            WEBSITE_SOURCE_RECORD_CATEGORIES,
            start=retrieved_at,
        )
    metadata = {
        "page_type": page_type,
        "crawl_authorization": ("simulation" if simulation else "approved_policy"),
        "site_terms_approval_reference": (
            ""
            if simulation
            else settings.WEBSITE_TERMS_APPROVAL_REFERENCES.get(
                _domain_key(response.url),
                "",
            )
        ),
        "verification_status": FACT_VERIFICATION_STATUS,
        "retrieved_at": retrieved_at.isoformat(),
        "content_sha256": content_hash,
        "excerpt": excerpt,
        "facts": [asdict(fact) for fact in facts],
        "redirect_count": response.redirects,
    }
    if page.published_at:
        metadata["published_at"] = page.published_at
    url_hash = hashlib.sha256(response.url.encode("utf-8")).hexdigest()
    external_id = f"website:{company.pk}:{url_hash}"
    defaults = {
        "company": company,
        "url": response.url,
        "title": title,
        "content_hash": content_hash,
        "retrieved_at": retrieved_at,
        "retention_expires_at": retention_expires_at,
        "metadata": metadata,
    }
    with transaction.atomic():
        existing, created = SourceRecord.objects.get_or_create(
            source=source,
            external_id=external_id,
            defaults=defaults,
        )
        if created:
            return "created"

        existing_metadata = dict(existing.metadata)
        next_metadata = dict(metadata)
        existing_metadata.pop("retrieved_at", None)
        next_metadata.pop("retrieved_at", None)
        unchanged = (
            all(
                getattr(existing, field) == value
                for field, value in defaults.items()
                if field
                not in {
                    "retrieved_at",
                    "retention_expires_at",
                    "metadata",
                }
            )
            and existing_metadata == next_metadata
        )
        if unchanged:
            existing.retrieved_at = defaults["retrieved_at"]
            existing.retention_expires_at = defaults["retention_expires_at"]
            existing.metadata = metadata
            existing.save(
                update_fields=[
                    "retrieved_at",
                    "retention_expires_at",
                    "metadata",
                ]
            )
            return "unchanged"
        for field, value in defaults.items():
            setattr(existing, field, value)
        existing.save(
            update_fields=[
                "company",
                "url",
                "title",
                "content_hash",
                "retrieved_at",
                "retention_expires_at",
                "metadata",
            ]
        )
        return "updated"


def _safe_title(title: str, company_name: str) -> str:
    if not _safe_factual_sentence(title, company_name):
        return ""
    return title[:500]


def _clean_text(value: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", value).split())


def _clean_page_text(value: str) -> str:
    normalized = unicodedata.normalize("NFKC", value)
    return "\n".join(
        cleaned
        for line in normalized.splitlines()
        if (cleaned := " ".join(line.split()))
    )


def _company_name_from_title(title: str) -> str:
    parts = re.split(r"\s+[|—–-]\s+", title.strip(), maxsplit=1)
    name = parts[0].strip(" -|—–")
    if (
        not name
        or len(name) > 255
        or name.casefold() in {"home", "search", "news", "blog", "company"}
    ):
        return ""
    return name


def _normalize_link(url: str, base_url: str) -> str:
    from apps.discovery.safe_http import _normalize_https_url

    try:
        normalized_base = _normalize_https_url(base_url, upgrade_http=True)
        normalized = _normalize_https_url(
            urljoin(normalized_base, url),
            upgrade_http=True,
        )
    except WebsiteFetchError as exc:
        raise ValueError(str(exc)) from exc
    if not _same_company_site(normalized, normalized_base):
        raise ValueError("External links are not followed.")
    return normalized


def _same_company_site(first_url: str, second_url: str) -> bool:
    first = urlsplit(first_url)
    second = urlsplit(second_url)
    first_host = (first.hostname or "").casefold()
    second_host = (second.hostname or "").casefold()
    first_host = first_host[4:] if first_host.startswith("www.") else first_host
    second_host = second_host[4:] if second_host.startswith("www.") else second_host
    first_port = first.port if first.port is not None else 443
    second_port = second.port if second.port is not None else 443
    return first_host == second_host and first_port == second_port


def _domain_key(url: str) -> str:
    return _normalize_domain(urlsplit(url).hostname or "")


def _is_domain_admitted(domain: str, allowed_domains: set[str]) -> bool:
    if domain in allowed_domains:
        return True
    if (
        settings.WEBSITE_AUTO_DOMAIN_ADMISSION_POLICY_REFERENCE
        != "HIVELAB-WEB-ACCESS-POLICY-001"
    ):
        return False
    return _bce_declared_company_for_domain(domain) is not None


def _bce_declared_company_for_domain(domain: str) -> Company | None:
    companies = list(
        Company.objects.filter(
            domain=domain,
            is_active=True,
            region__in=("wallonia", "brussels"),
            source_records__source__source_type="bce_csv",
            source_records__retention_expires_at__gt=timezone.now(),
            source_records__metadata__format=BCE_OPEN_DATA_FORMAT,
            source_records__metadata__enterprise_domain=domain,
            source_records__metadata__enterprise_active=True,
            source_records__metadata__enterprise_region__in=(
                "wallonia",
                "brussels",
            ),
        )
        .distinct()
        .order_by("pk")[:2]
    )
    return companies[0] if len(companies) == 1 else None


def _normalize_domain(value: str) -> str:
    hostname = value.strip().casefold().rstrip(".")
    return hostname[4:] if hostname.startswith("www.") else hostname


def _strip_query_and_fragment(url: str) -> str:
    parts = urlsplit(url)
    return parts._replace(query="", fragment="").geturl()


def _page_type(url: str) -> str:
    path = urlsplit(url).path.casefold()
    if path in {"", "/"}:
        return "homepage"
    for page_type, terms in PAGE_TYPE_TERMS.items():
        if any(term in path for term in terms):
            return page_type
    return "other"


def _page_priority(url: str) -> int:
    if _page_type(url) == "homepage":
        return -1
    page_type = _page_type(url)
    priority = {
        "products_services": 0,
        "locations": 1,
        "operations": 2,
        "news_projects": 3,
        "recruitment": 4,
        "technology": 5,
        "about": 6,
    }
    return priority.get(page_type, 10)


def _is_skipped_path(url: str) -> bool:
    path = urlsplit(url).path.casefold()
    utility_segments = {
        "cart",
        "basket",
        "checkout",
        "wishlist",
        "panier",
        "winkelwagen",
    }
    return (
        any(term in path for term in SKIPPED_PATH_TERMS)
        or bool(utility_segments.intersection(path.split("/")))
        or any(
            re.fullmatch(
                r"(?:login|wp-login|account|my-account|mon-compte)"
                r"(?:-\d+)?(?:\.php)?",
                segment,
            )
            for segment in path.split("/")
        )
        or path.endswith(".pdf")
    )


def _is_html(content_type: str) -> bool:
    media_type = content_type.split(";", 1)[0].strip().casefold()
    return not media_type or media_type in {
        "text/html",
        "application/xhtml+xml",
    }
