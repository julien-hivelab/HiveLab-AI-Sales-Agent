# Company website enrichment

See [HIVELAB-WEB-ACCESS-POLICY-001](./HIVELAB-WEB-ACCESS-POLICY-001.md) for the
approved S2-P06 access and retention rules. A BCE-declared website is a candidate
domain, not proof of ownership or authorization. Real access remains disabled
unless the domain, terms, retention policy, and pilot authorization pass preflight.

Website enrichment is opt-in. `WEBSITE_ENRICHMENT_ENABLED`,
`WEBSITE_RECURSIVE_CRAWL_ENABLED`, and `DISCOVERY_ORIGINAL_PAGE_FETCH_ENABLED`
default to `false`; the explicit domain allowlist defaults to empty. Discovery
may admit a BCE-declared domain only when
`WEBSITE_AUTO_DOMAIN_ADMISSION_POLICY_REFERENCE` matches the approved policy and
one unambiguous active BCE-provenanced company record supplies that domain.
Each domain still needs an external terms approval reference; a BCE entry or
internal policy does not grant external reuse rights. Recursive link traversal
is independently disabled for S2-P06. Tests inject a fake connection factory
and never contact real websites.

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

The recursive link crawler is independently controlled by
`WEBSITE_RECURSIVE_CRAWL_ENABLED`; keep it `false` for S2-P06. Explicitly
selected pages can still be fetched when enrichment and original-page access
are separately authorized. The general default per-domain page cap is five.
The S2-P06 pilot limit is three business pages per company and thirty HTTP requests in total, including
robots.txt, failed attempts, redirects, and fallback connection attempts to
validated public DNS addresses. Quota reservations are atomic and shared across
AgentRuns, so retries do not reset them. The service follows only same-site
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
time, SHA-256 content hash, title, excerpt, unverified facts, the
`crawl_authorization` decision, and the external terms approval reference.
Technical page-type and redirect metadata is removed after thirty days; the
source authorization reference remains with the evidence.

Raw HTML is held in memory only and is not persisted. Source facts and provenance
are retained for at most twelve months; qualification candidates and commercial
hypotheses for at most six months; technical logs without personal data for at most
thirty days. A stricter source rule takes precedence.
Page bodies and obvious direct contact data such as email addresses and phone
numbers are not stored. Person-like name patterns are conservatively excluded
from fact excerpts. No company or signal is created or modified.

Configuration variables are documented in `.env.example`. The checked-in
defaults are intentionally safe and do not initiate a crawl.
