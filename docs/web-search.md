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

Official references:

- [Brave Web Search API reference](https://api-dashboard.search.brave.com/documentation)
- [Brave rate-limiting guide](https://api-dashboard.search.brave.com/documentation/guides/rate-limiting)
