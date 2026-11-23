# Commercial signal detection

`SignalDetectionService` classifies only facts already stored in `SourceRecord`;
it performs no HTTP requests and uses no LLM. A source must be enabled,
`source_type=website`, linked to the requested company, point to that company's
own HTTPS website, and carry the secure-enrichment provenance marker,
content hash, page type, and an unverified fact whose URL matches the record.
Search result snippets and records without an exploitable excerpt are ignored.

## Campaign rules

`seed_campaigns` adds defaults under `Campaign.filters["signals"]["rules"]`
only when that key is absent. Existing custom rules remain unchanged. Each rule
has an ID, extensible category, classification, one or more regular-expression
patterns, optional exclusion patterns, and confidence:

```json
{
  "id": "odoo-usage-explicit",
  "category": "odoo_usage",
  "classification": "usage",
  "patterns": ["..."],
  "exclude_patterns": ["..."],
  "confidence": 0.96
}
```

Campaign validation checks the shape, IDs, confidence range, and regex syntax.
Categories are data, not a closed enum, so campaign-specific categories do not
require changes to the detection engine.

Defaults include the Odoo, retail, and industry taxonomies. Detection excludes
configured negation and provider/customer-service contexts where appropriate.
Only explicit non-mention classifications become `verified`; generic
technology mentions remain `unverified`. Here, `verified` means the matching
statement was observed on the company's authorized website. It does not prove
the statement's independent truth. A `rejected` decision is preserved on
re-import.

## Provenance and deduplication

Each signal stores the company, required campaign, category, source record,
source URL (through `SourceRecord`), evidence excerpt, observation time,
optional publication time, confidence, verification status, and matching rule
ID. The signal identity combines company, campaign, source record, category,
and a normalized evidence hash. Re-imports update that observation; another
`SourceRecord` remains a separate signal so its provenance is retained.
The migration refuses to proceed if legacy signals lack a campaign or
evidence; those records must be reviewed and mapped rather than guessed.

Email addresses, phone-like strings, and person-like name patterns are excluded
from evidence. The checks are deliberately conservative and may discard
otherwise useful excerpts.

The rule engine is deterministic but text patterns are not language
understanding: subtle negation, quotation, sarcasm, or provider/customer context
can still cause false positives or negatives. Review signal evidence before
using it for decisions. No prospect qualification, outreach, or contact
collection is performed.
