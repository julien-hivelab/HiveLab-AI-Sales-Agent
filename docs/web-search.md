# Web search foundation

The web-search path is a discovery aid only. Search results are unverified leads;
they do not create companies or business signals, and they are never treated as
evidence that a commercial signal is true.

## Configuration

The default provider is deterministic and local:

```dotenv
WEB_SEARCH_ENABLED=false
WEB_SEARCH_PROVIDER=simulated
WEB_SEARCH_MAX_QUERIES=50
WEB_SEARCH_MAX_REQUESTS=100
WEB_SEARCH_MAX_RESULTS=1000
WEB_SEARCH_PAGE_SIZE=20
WEB_SEARCH_TIMEOUT_SECONDS=5
WEB_SEARCH_MAX_RESPONSE_BYTES=1048576
BRAVE_SEARCH_API_KEY=
BRAVE_SEARCH_RESULT_RETENTION_DAYS=0
DISCOVERY_PILOT_MAX_BRAVE_REQUESTS=36
DISCOVERY_PILOT_MAX_CANDIDATES=30
DISCOVERY_PILOT_MAX_ENRICHMENT_PAGES=30
```

`WEB_SEARCH_ENABLED` must be explicitly enabled before selecting `brave`.
Selecting Brave without enabling it or without an API key raises a configuration
error. There is no automatic provider fallback. The simulation makes no network
requests.

Query keywords and templates are read from
`Campaign.filters["discovery"]`. Localized campaign defaults can be customized
in Django Admin; `seed_campaigns` adds missing localized fields without
replacing existing values. Exclusion terms filter result titles and excerpts.

## Brave adapter status

The optional adapter uses the documented Brave Web Search endpoint:
`https://api.search.brave.com/res/v1/web/search`, authenticated with the
`X-Subscription-Token` header. The official API documentation describes
`count` up to 20, `offset` from 0 through 9, and the
`query.more_results_available` pagination flag. Search language and country
are sent as `search_lang` and `country=BE`; Wallonia and Brussels are included
in the query text, since country targeting alone does not establish a Belgian
sub-region.

The adapter records the documented `X-RateLimit-*` headers, stops on HTTP 429
and 5xx responses, and does not retry automatically. Quota values and costs
depend on the account plan and are not encoded in this project. A response size
cap, explicit timeout, and disabled redirects are enforced. No live Brave
request has been made as part of this implementation. The account-specific
quota, pricing, retention, and usage terms must be confirmed before enabling
the provider.

## Candidate persistence and human review

Search results are persisted as `DiscoveryCandidate` records, not as `Company`,
`SourceRecord`, or `CompanySignal` rows. The stable fingerprint includes the
campaign, provider, and canonical result URL; the same result can therefore be
reviewed separately for different campaigns, while retries do not duplicate it.
Candidates remain `pending` unless the deterministic identity checks find an
ambiguous or conflicting match. A match is only a proposal; a result never
creates a company or a verified signal by itself.

Review candidates in Django Admin at
`/admin/discovery/discoverycandidate/`. Filter by campaign and status, inspect the
source and proposed match, and use the Accept, Reject, or Mark ambiguous actions.
Acceptance locks the candidate in a database transaction, reuses a reliable
existing-company match where available, and otherwise creates a company only
after an explicit human action. Similar names alone are not merged.

Brave is disabled by default. `BRAVE_SEARCH_RESULT_RETENTION_DAYS=0` prevents
Brave results from being saved; set a positive value only after confirming the
account's retention terms. Saved provider candidates carry an expiry and are
hidden from the review list after that time. Schedule the purge command in line
with the confirmed retention policy:

```powershell
.\backend\.venv\Scripts\python.exe backend\manage.py purge_expired_discovery_candidates --dry-run
.\backend\.venv\Scripts\python.exe backend\manage.py purge_expired_discovery_candidates
```

Server-side, database-locked per-AgentRun limits cap Brave request attempts at
36, retained candidates at 30, and enrichment page attempts at 30. A request
attempt is reserved before calling Brave so concurrency, retries, or a worker
crash cannot hide possible provider usage; an attempt left `started` is
conservatively counted. No price or cost is calculated as confirmed by this
project.

Official references:

- [Brave Web Search API reference](https://api-dashboard.search.brave.com/documentation)
- [Brave rate-limiting guide](https://api-dashboard.search.brave.com/documentation/guides/rate-limiting)
