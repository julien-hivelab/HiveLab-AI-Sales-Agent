# Company website enrichment

Website enrichment is opt-in. `WEBSITE_ENRICHMENT_ENABLED` defaults to
`false`, and `WEBSITE_ENRICHMENT_ALLOWED_DOMAINS` defaults to empty. The
service will not request a site unless it is explicitly enabled and its
normalized domain is allow-listed. Review site terms and applicable
permissions before adding a domain; allow-listing and robots rules do not
establish legal authorization. Tests inject a fake connection factory and
never contact real websites.

## Fetching and limits

The fetcher upgrades an initial HTTP URL to HTTPS and never downgrades a
redirect. It uses a named User-Agent, separate connection/read timeouts, a
compressed response cap, a decompressed response cap, and a redirect limit.
URLs with credentials or query strings are not retained; links to another site
are ignored, and redirects must remain on the same host (a `www` alias is
allowed).

Before each connection, all DNS answers are checked and must be globally
routable. Local, reserved, link-local, private, loopback, and cloud metadata
addresses are blocked. The validated IP address is pinned for the TCP
connection, while TLS certificate verification and SNI use the original
hostname. Each redirect is resolved and checked again.

`robots.txt` is fetched through the same safe client and cached per host. A
missing robots file allows access; a rule denial or an unavailable/forbidden
robots file blocks access. This is a technical crawl policy only: it does not
grant legal authorization or replace review of site terms and reuse rights.
Authentication, CAPTCHA, and access restrictions are not bypassed.

The default per-domain page cap is five. The service follows only same-site
links and skips contact, team, staff, privacy, and legal paths. Query strings
are removed before fetch and provenance storage.

## Extraction and provenance

Extraction is deterministic and keyword-based; it does not use an LLM. It
records company name, sector, product/service, location, technology mention,
recruitment, and production/logistics facts when supported by page text.
Technology facts use the category `technology_mention`; they do not assert
that a company uses the technology. Each fact carries its source URL, excerpt,
and `unverified` status.

The service stores one `SourceRecord` per company and page, using a stable
external ID for idempotent updates. The record includes the URL, retrieval
time, SHA-256 content hash, title, page type, excerpt, and unverified facts.
It also records `crawl_authorization: explicit_domain_allowlist` to identify
pages fetched only after explicit domain allow-listing.
Page bodies and obvious direct contact data such as email addresses and phone
numbers are not stored. Person-like name patterns are conservatively excluded
from fact excerpts. No company or signal is created or modified.

Configuration variables are documented in `.env.example`. The checked-in
defaults are intentionally safe and do not initiate a crawl.
