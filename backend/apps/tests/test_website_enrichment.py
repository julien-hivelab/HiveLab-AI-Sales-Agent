import gzip
import hashlib
from datetime import timedelta

import pytest
from django.contrib.auth import get_user_model
from django.test import override_settings
from django.utils import timezone

from apps.companies.models import Company
from apps.discovery.bce_csv import BCE_OPEN_DATA_FORMAT
from apps.discovery.models import DataSource, SourceRecord, SourceRetentionPolicy
from apps.discovery.safe_http import (
    HttpPageResponse,
    RobotsDisallowed,
    RobotsPolicy,
    SafeWebsiteHttpClient,
    UnsafeWebsiteUrl,
    WebsiteFetchError,
)
from apps.discovery.website_enrichment import (
    CompanyEnrichmentService,
    DiscoveredPageEnrichment,
    _is_domain_admitted,
    parse_website_page,
)

pytestmark = pytest.mark.django_db

PUBLIC_IP = "93.184.216.34"


@pytest.fixture(autouse=True)
def allow_test_domains(settings):
    settings.WEBSITE_ENRICHMENT_ENABLED = True
    settings.WEBSITE_RECURSIVE_CRAWL_ENABLED = True
    settings.WEBSITE_ENRICHMENT_ALLOWED_DOMAINS = (
        "example.test",
        "hivelab.example.test",
    )
    settings.WEBSITE_TERMS_APPROVAL_REFERENCES = {
        "example.test": "test-only",
        "hivelab.example.test": "test-only",
    }


@pytest.fixture(autouse=True)
def approved_website_retention_policy(db):
    approver = get_user_model().objects.create_user(username="website-policy-approver")
    SourceRetentionPolicy.objects.create(
        source_key="website",
        approved=True,
        approval_reference="test-only",
        approved_at=timezone.now(),
        approved_by=approver,
        source_records_retention_days=30,
        result_urls_retention_days=30,
        result_titles_retention_days=30,
        result_excerpts_retention_days=30,
        fingerprints_retention_days=30,
        page_content_retention_days=30,
        facts_retention_days=30,
        signals_retention_days=30,
        signal_evidence_retention_days=30,
        technical_metadata_retention_days=30,
        audit_metadata_retention_days=30,
    )


def test_automatic_domain_admission_requires_unique_active_regional_official_bce():
    now = timezone.now()
    company = Company.objects.create(
        name="Example Legal Company",
        enterprise_number="0400522797",
        domain="example.test",
        website="https://example.test/",
        region="wallonia",
        is_active=True,
    )
    source = DataSource.objects.create(
        name="Official BCE Open Data",
        source_type="bce_csv",
    )
    record = SourceRecord.objects.create(
        company=company,
        source=source,
        external_id="official-bce-record",
        url="https://local.invalid/bce/snapshot",
        content_hash="a" * 64,
        retrieved_at=now,
        retention_expires_at=now + timedelta(days=365),
        metadata={
            "format": BCE_OPEN_DATA_FORMAT,
            "enterprise_domain": "example.test",
            "enterprise_active": True,
            "enterprise_region": "wallonia",
        },
    )

    with override_settings(
        WEBSITE_AUTO_DOMAIN_ADMISSION_POLICY_REFERENCE=(
            "HIVELAB-WEB-ACCESS-POLICY-001"
        ),
        WEBSITE_ENRICHMENT_ALLOWED_DOMAINS=(),
    ):
        assert _is_domain_admitted("example.test", set())
        record.retention_expires_at = now - timedelta(seconds=1)
        record.save(update_fields=["retention_expires_at"])
        assert not _is_domain_admitted("example.test", set())

        record.retention_expires_at = now + timedelta(days=365)
        record.save(update_fields=["retention_expires_at"])
        record.metadata["format"] = "synthetic"
        record.save(update_fields=["metadata"])
        assert not _is_domain_admitted("example.test", set())


def test_original_page_fetch_requires_server_side_quota_reservations():
    client, requests = make_client({"/": html_response("<p>Not fetched</p>")})
    with override_settings(DISCOVERY_ORIGINAL_PAGE_FETCH_ENABLED=True):
        with pytest.raises(WebsiteFetchError, match="requires reserved pilot quotas"):
            DiscoveredPageEnrichment().inspect(
                "https://example.test/",
                client=client,
            )
    assert requests == []


class FakeHttpResponse:
    def __init__(
        self,
        status: int = 200,
        *,
        headers: dict[str, str] | None = None,
        body: bytes = b"",
    ) -> None:
        self.status = status
        self._headers = headers or {"Content-Type": "text/html; charset=utf-8"}
        self._body = body

    def getheaders(self):
        return list(self._headers.items())

    def read(self, size: int = -1) -> bytes:
        if size < 0:
            size = len(self._body)
        result = self._body[:size]
        self._body = self._body[size:]
        return result


class FakeConnection:
    def __init__(self, host, port, address, route, requests) -> None:
        self.host = host
        self.port = port
        self.address = address
        self.route = route
        self.requests = requests
        self.path = ""
        self.headers = {}

    def request(self, method, path, *, headers):
        self.path = path
        self.headers = headers
        self.requests.append(
            {
                "method": method,
                "host": self.host,
                "port": self.port,
                "address": self.address,
                "path": path,
                "headers": headers,
            }
        )

    def getresponse(self):
        return self.route(self.host, self.path)

    def close(self):
        return None


def make_client(
    routes: dict[str, FakeHttpResponse] | None = None,
    *,
    resolver=None,
    max_response_bytes: int = 1024 * 1024,
    max_decompressed_bytes: int = 4 * 1024 * 1024,
    max_redirects: int = 5,
    connect_timeout: float = 2,
    read_timeout: float = 3,
):
    requests = []
    routes = routes or {}

    def route(host, path):
        return routes.get(
            path,
            FakeHttpResponse(404, headers={"Content-Type": "text/plain"}),
        )

    def connection_factory(host, port, address, connect, read):
        assert connect == connect_timeout
        assert read == read_timeout
        return FakeConnection(host, port, address, route, requests)

    client = SafeWebsiteHttpClient(
        connect_timeout=connect_timeout,
        read_timeout=read_timeout,
        max_response_bytes=max_response_bytes,
        max_decompressed_bytes=max_decompressed_bytes,
        max_redirects=max_redirects,
        resolver=resolver or (lambda host, port: [PUBLIC_IP]),
        connection_factory=connection_factory,
    )
    return client, requests


def html_response(html: str, *, url: str = "") -> FakeHttpResponse:
    return FakeHttpResponse(
        200,
        headers={"Content-Type": "text/html; charset=utf-8"},
        body=html.encode(),
    )


def test_safe_fetcher_prefers_https_sends_identifying_user_agent_and_strips_query():
    client, requests = make_client({"/": html_response("<title>Example</title>")})

    response = client.get("http://example.test/?access_token=secret#section")
    explicit_port_response = client.get("http://example.test:80/")

    assert response.url == "https://example.test/"
    assert explicit_port_response.url == "https://example.test/"
    assert requests[0]["headers"]["User-Agent"] == "HiveLabEnrichmentBot/1.0"
    assert requests[0]["address"] == PUBLIC_IP
    assert requests[0]["path"] == "/"
    assert requests[1]["port"] == 443

    with pytest.raises(UnsafeWebsiteUrl, match="outside the valid range"):
        client.get("https://example.test:0/")


def test_private_local_reserved_and_metadata_addresses_are_blocked_before_connect():
    connection_attempts = []
    client = SafeWebsiteHttpClient(
        connect_timeout=1,
        read_timeout=1,
        max_response_bytes=100,
        max_decompressed_bytes=100,
        max_redirects=2,
        resolver=lambda host, port: ["127.0.0.1"],
        connection_factory=lambda *args: connection_attempts.append(args),
    )

    with pytest.raises(UnsafeWebsiteUrl, match="Non-public"):
        client.get("https://private.example.test/")
    with pytest.raises(UnsafeWebsiteUrl, match="metadata"):
        client.get("https://metadata.google.internal/")
    assert connection_attempts == []


def test_dns_rebinding_cannot_change_the_pinned_connection_address():
    resolution_calls = []
    connection_addresses = []

    def resolver(host, port):
        resolution_calls.append(host)
        if len(resolution_calls) == 1:
            return [PUBLIC_IP]
        return ["127.0.0.1"]

    def connection_factory(host, port, address, connect, read):
        connection_addresses.append(address)
        return FakeConnection(
            host,
            port,
            address,
            lambda _host, _path: html_response("<p>Public site</p>"),
            [],
        )

    client = SafeWebsiteHttpClient(
        connect_timeout=1,
        read_timeout=1,
        max_response_bytes=100,
        max_decompressed_bytes=100,
        max_redirects=2,
        resolver=resolver,
        connection_factory=connection_factory,
    )

    response = client.get("https://example.test/")

    assert response.status_code == 200
    assert resolution_calls == ["example.test"]
    assert connection_addresses == [PUBLIC_IP]


def test_redirects_are_revalidated_and_cross_site_or_private_targets_are_rejected():
    client, requests = make_client(
        {
            "/start": FakeHttpResponse(
                302,
                headers={"Location": "/final"},
            ),
            "/final": html_response("<p>Done</p>"),
        }
    )
    response = client.get("https://example.test/start")
    assert response.url == "https://example.test/final"
    assert response.redirects == 1
    assert len(requests) == 2

    private_resolutions = []

    def resolver(host, port):
        private_resolutions.append(host)
        return [PUBLIC_IP] if len(private_resolutions) == 1 else ["10.0.0.8"]

    rebinding_client, rebinding_requests = make_client(
        {
            "/start": FakeHttpResponse(302, headers={"Location": "/next"}),
        },
        resolver=resolver,
    )
    with pytest.raises(UnsafeWebsiteUrl, match="Non-public"):
        rebinding_client.get("https://example.test/start")
    assert len(rebinding_requests) == 1
    assert private_resolutions == ["example.test", "example.test"]

    cross_site_client, cross_site_requests = make_client(
        {
            "/": FakeHttpResponse(
                302,
                headers={"Location": "https://other.example.test/"},
            )
        }
    )
    with pytest.raises(UnsafeWebsiteUrl, match="Cross-site"):
        cross_site_client.get("https://example.test/")
    assert len(cross_site_requests) == 1


def test_redirect_limit_is_enforced():
    client, _ = make_client(
        {
            "/": FakeHttpResponse(302, headers={"Location": "/again"}),
            "/again": FakeHttpResponse(302, headers={"Location": "/"}),
        },
        max_redirects=1,
    )
    with pytest.raises(WebsiteFetchError, match="Maximum redirect"):
        client.get("https://example.test/")


def test_http_budget_reserves_robots_and_each_redirect_attempt():
    client, requests = make_client(
        {
            "/robots.txt": FakeHttpResponse(
                404,
                headers={"Content-Type": "text/plain"},
            ),
            "/start": FakeHttpResponse(302, headers={"Location": "/final"}),
            "/final": html_response("<p>Done</p>"),
        }
    )
    budget_attempts = []

    def callback():
        budget_attempts.append("reserved")

    robots = RobotsPolicy(client, request_budget_callback=callback)

    response = client.get(
        "https://example.test/start",
        authorize_url=robots.allows,
        request_budget_callback=callback,
    )

    assert response.status_code == 200
    assert [request["path"] for request in requests] == [
        "/robots.txt",
        "/start",
        "/final",
    ]
    assert len(budget_attempts) == 3


def test_http_budget_reserves_each_resolved_address_attempt():
    requests = []
    addresses = ["93.184.216.34", "93.184.216.35"]
    routes = {"/": html_response("<p>Done</p>")}
    budget_attempts = []

    def route(host, path):
        return routes.get(path, FakeHttpResponse(404))

    def connection_factory(host, port, address, connect, read):
        if address == addresses[0]:
            raise OSError("simulated connection failure")
        return FakeConnection(host, port, address, route, requests)

    client = SafeWebsiteHttpClient(
        connect_timeout=2,
        read_timeout=3,
        max_response_bytes=1024,
        max_decompressed_bytes=2048,
        max_redirects=2,
        resolver=lambda host, port: addresses,
        connection_factory=connection_factory,
    )
    response = client.get(
        "https://example.test/",
        request_budget_callback=lambda: budget_attempts.append("reserved"),
    )

    assert response.status_code == 200
    assert len(budget_attempts) == 2
    assert client.requests_made == 2
    assert [request["address"] for request in requests] == [addresses[1]]


def test_response_limits_reject_large_compressed_and_decompression_bomb_bodies():
    oversized_client, _ = make_client(
        {
            "/": FakeHttpResponse(
                headers={
                    "Content-Type": "text/html",
                    "Content-Length": "50",
                },
                body=b"x" * 50,
            )
        },
        max_response_bytes=20,
    )
    with pytest.raises(WebsiteFetchError, match="Compressed response"):
        oversized_client.get("https://example.test/")

    bomb = gzip.compress(b"A" * 100_000)
    decompression_client, _ = make_client(
        {
            "/": FakeHttpResponse(
                headers={
                    "Content-Type": "text/html",
                    "Content-Encoding": "gzip",
                    "Content-Length": str(len(bomb)),
                },
                body=bomb,
            )
        },
        max_response_bytes=100_000,
        max_decompressed_bytes=100,
    )
    with pytest.raises(WebsiteFetchError, match="Decompressed response"):
        decompression_client.get("https://example.test/")


def test_timeout_and_http_statuses_are_reported_without_network_access():
    def timeout_factory(*args):
        raise TimeoutError("simulated timeout")

    timeout_client = SafeWebsiteHttpClient(
        connect_timeout=1,
        read_timeout=1,
        max_response_bytes=100,
        max_decompressed_bytes=100,
        max_redirects=1,
        resolver=lambda host, port: [PUBLIC_IP],
        connection_factory=timeout_factory,
    )
    with pytest.raises(WebsiteFetchError, match="HTTP request failed"):
        timeout_client.get("https://example.test/")

    for status in (403, 404, 429, 500):
        client, _ = make_client(
            {"/": FakeHttpResponse(status, headers={"Content-Type": "text/html"})}
        )
        response = client.get("https://example.test/")
        assert response.status_code == status
        assert response.body == b""


def test_robots_rules_are_cached_and_disallow_blocked_pages():
    client, requests = make_client(
        {
            "/robots.txt": FakeHttpResponse(
                200,
                headers={"Content-Type": "text/plain"},
                body=b"User-agent: *\nDisallow: /private\n",
            )
        }
    )
    robots = RobotsPolicy(client)

    assert robots.allows("https://example.test/public")
    assert not robots.allows("https://example.test/private")
    with pytest.raises(RobotsDisallowed):
        client.get(
            "https://example.test/private",
            authorize_url=robots.allows,
        )
    assert len(requests) == 1
    assert robots.requests_made == 1


def test_html_parser_handles_empty_malformed_html_and_skips_hidden_or_active_content():
    empty = parse_website_page(
        type(
            "Page",
            (),
            {
                "url": "https://example.test/",
                "body": b"",
                "headers": {"content-type": "text/html"},
            },
        )()
    )
    assert empty.title == ""
    assert empty.text == ""

    malformed = parse_website_page(
        type(
            "Page",
            (),
            {
                "url": "https://example.test/",
                "body": (
                    b"<title>Example</title>"
                    b"<p>Odoo service<br>"
                    b"<script>RFID private</script>"
                    b"<div hidden>Secret SAP</div>"
                ),
                "headers": {"content-type": "text/html"},
            },
        )()
    )
    assert malformed.title == "Example"
    assert "Odoo service" in malformed.text
    assert "private" not in malformed.text
    assert "Secret SAP" not in malformed.text


def test_service_extracts_safe_facts_and_is_idempotent():
    company = Company.objects.create(
        name="Hive Lab",
        domain="hivelab.example.test",
        website="https://hivelab.example.test/",
    )
    homepage = (
        "<title>Hive Lab - Home</title>"
        '<meta name="description" content="Technology services for retail.">'
        '<meta property="article:published_time" '
        'content="2026-10-12T08:30:00+02:00">'
        "<p>Our solutions include Odoo and RFID for warehouse logistics "
        "in Brussels.</p>"
        "<p>Contact sales@example.test or call +32 2 555 1234.</p>"
        "<p>Jane Doe uses Odoo for retail sales.</p>"
        "<p>John uses RFID in production.</p>"
        '<a href="/about">About</a><a href="/about">About us</a>'
        '<a href="/contact">Contact</a><a href="https://other.example.test/">External</a>'
    )
    about = "<title>About Hive Lab</title><p>We provide ERP products.</p>"
    client, requests = make_client(
        {
            "/robots.txt": FakeHttpResponse(404),
            "/": html_response(homepage),
            "/about": html_response(about),
        }
    )
    service = CompanyEnrichmentService()

    first = service.enrich([company], client=client, max_pages_per_domain=5)

    assert first.stats["pages_fetched"] == 2
    assert first.stats["records_created"] == 2
    assert first.stats["robots_requests"] == 1
    assert any(fact.category == "technology_mention" for fact in first.facts)
    assert any(
        fact.category == "sector" and fact.value == "retail" for fact in first.facts
    )
    assert any(
        fact.category == "location" and fact.value == "Brussels" for fact in first.facts
    )
    assert all(fact.verification_status == "unverified" for fact in first.facts)
    assert all(
        fact.source_url.startswith("https://hivelab.example.test/")
        for fact in first.facts
    )
    assert all(
        "sales@example.test" not in fact.excerpt
        and "555 1234" not in fact.excerpt
        and "Jane Doe" not in fact.excerpt
        and "John uses" not in fact.excerpt
        for fact in first.facts
    )
    assert len([request for request in requests if request["path"] == "/about"]) == 1
    records = {
        record.url: record for record in SourceRecord.objects.filter(company=company)
    }
    home_record = records["https://hivelab.example.test/"]
    assert home_record.content_hash == hashlib.sha256(homepage.encode()).hexdigest()
    assert home_record.metadata["verification_status"] == "unverified"
    assert home_record.metadata["page_type"] == "homepage"
    assert home_record.metadata["published_at"] == "2026-10-12T08:30:00+02:00"
    assert home_record.metadata["facts"]
    assert DataSource.objects.count() == 1
    assert "sales@example.test" not in str(home_record.metadata)
    assert "555 1234" not in str(home_record.metadata)
    assert "Jane Doe" not in str(home_record.metadata)
    assert "John uses" not in str(home_record.metadata)

    second_client, _ = make_client(
        {
            "/robots.txt": FakeHttpResponse(404),
            "/": html_response(homepage),
            "/about": html_response(about),
        }
    )
    second = service.enrich([company], client=second_client, max_pages_per_domain=5)
    assert SourceRecord.objects.filter(company=company).count() == 2
    assert second.stats["records_created"] == 0
    assert second.stats["records_unchanged"] == 2


def test_extraction_preserves_distinct_commercial_excerpts_without_contacts():
    from apps.discovery.website_enrichment import extract_website_facts

    page = parse_website_page(
        HttpPageResponse(
            url="https://example.test/",
            status_code=200,
            headers={"content-type": "text/html; charset=utf-8"},
            body=(
                b"<p>Nous proposons des produits pour les professionnels.</p>"
                b"<p>Nos produits sont disponibles en boutique en ligne.</p>"
                b"<p>Notre atelier assure la fabrication et la livraison.</p>"
                b"<p>Contactez sales@example.test pour notre logiciel Odoo.</p>"
            ),
        )
    )
    facts = extract_website_facts(page, "https://example.test/")
    excerpts = {fact.excerpt for fact in facts}
    assert any("professionnels" in excerpt for excerpt in excerpts)
    assert any("boutique en ligne" in excerpt for excerpt in excerpts)
    assert any("fabrication" in excerpt for excerpt in excerpts)
    assert all("sales@example.test" not in excerpt for excerpt in excerpts)
    assert all(fact.verification_status == "unverified" for fact in facts)


def test_page_limit_deduplicates_links_and_disabled_mode_makes_no_request():
    company = Company.objects.create(
        name="Example Company",
        website="https://example.test/",
    )
    client, requests = make_client(
        {
            "/robots.txt": FakeHttpResponse(404),
            "/": html_response(
                "<title>Example Company</title>"
                '<a href="/products">Products</a><a href="/about">About</a>'
            ),
            "/products": html_response("<p>Retail products and Odoo.</p>"),
        }
    )
    report = CompanyEnrichmentService().enrich(
        [company],
        client=client,
        max_pages_per_domain=1,
    )
    assert report.stats["pages_attempted"] == 1
    assert report.stats["domain_page_limit_reached"] == 1
    assert (
        len([request for request in requests if request["path"] != "/robots.txt"]) == 1
    )
    with override_settings(WEBSITE_ENRICHMENT_ENABLED=False):
        with pytest.raises(WebsiteFetchError, match="disabled"):
            CompanyEnrichmentService().enrich([company])


def test_recursive_crawl_disabled_fetches_only_the_start_page():
    company = Company.objects.create(
        name="Example Company",
        website="https://example.test/",
    )
    client, requests = make_client(
        {
            "/robots.txt": FakeHttpResponse(404),
            "/": html_response(
                "<title>Example Company</title><a href='/news'>News</a>"
            ),
            "/news": html_response("<p>New store opening.</p>"),
        }
    )

    with override_settings(WEBSITE_RECURSIVE_CRAWL_ENABLED=False):
        report = CompanyEnrichmentService().enrich(
            [company],
            client=client,
            max_pages_per_domain=3,
        )

    fetched_paths = [
        request["path"] for request in requests if request["path"] != "/robots.txt"
    ]
    assert fetched_paths == ["/"]
    assert report.stats["pages_fetched"] == 1


def test_unapproved_domain_is_not_requested_or_persisted():
    company = Company.objects.create(
        name="Unapproved Company",
        website="https://unapproved.example.test/",
    )
    client, requests = make_client()

    with override_settings(WEBSITE_ENRICHMENT_ALLOWED_DOMAINS=()):
        report = CompanyEnrichmentService().enrich([company], client=client)

    assert requests == []
    assert report.errors[0]["message"] == (
        "Website domain is not explicitly allow-listed."
    )
    assert not SourceRecord.objects.filter(company=company).exists()
    assert not DataSource.objects.exists()
