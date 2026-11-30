import hashlib
import re
from urllib.parse import urlsplit

import httpx
from django.conf import settings


class OdooError(Exception):
    pass


class OdooClient:
    def __init__(self):
        self.url = settings.ODOO_URL.rstrip("/")
        self.database = settings.ODOO_DATABASE
        self.key = settings.ODOO_API_KEY
        parsed = urlsplit(self.url)
        if (
            parsed.scheme != "https"
            or not parsed.hostname
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
            or not self.key
        ):
            raise OdooError("Odoo configuration is incomplete or invalid.")

    @property
    def fingerprint(self):
        return hashlib.sha256(f"{self.url}\n{self.database}".encode()).hexdigest()

    def call(self, model, method, data):
        headers = {"Authorization": f"bearer {self.key}"}
        if self.database:
            headers["X-Odoo-Database"] = self.database
        try:
            response = httpx.post(
                f"{self.url}/json/2/{model}/{method}",
                json=data,
                headers=headers,
                timeout=settings.ODOO_TIMEOUT_SECONDS,
                follow_redirects=False,
                trust_env=False,
            )
            response.raise_for_status()
            return response.json()
        except (httpx.HTTPError, ValueError):
            raise OdooError(
                "Odoo request failed; check configuration and access."
            ) from None

    def fields(self, model):
        fields = self.call(model, "fields_get", {"attributes": ["type", "selection"]})
        if not isinstance(fields, dict):
            raise OdooError("Invalid Odoo field metadata.")
        return fields

    def duplicates(self, company, content):
        fields = self.fields("crm.lead")
        if not {"id", "name"}.issubset(set(fields)):
            raise OdooError("Required Odoo lead fields unavailable.")
        domain = [["name", "=ilike", company.name]]
        if "partner_name" in fields:
            domain = ["|", *domain, ["partner_name", "=ilike", company.name]]
        host = urlsplit(company.website).hostname if company.website else None
        if host and "website" in fields:
            domain = ["|", *domain, ["website", "ilike", host.removeprefix("www.")]]
        rows = self.call(
            "crm.lead",
            "search_read",
            {
                "domain": domain,
                "fields": ["id", "name"],
                "limit": 51,
                "context": {"active_test": False},
            },
        )
        if not isinstance(rows, list) or len(rows) > 50:
            raise OdooError("Duplicate lookup incomplete.")
        if any(
            not isinstance(row, dict)
            or not isinstance(row.get("id"), int)
            or not isinstance(row.get("name"), str)
            for row in rows
        ):
            raise OdooError("Invalid duplicate lookup response.")
        result = [
            {"id": row["id"], "name": row["name"], "model": "crm.lead"} for row in rows
        ]
        partner_fields = self.fields("res.partner")
        if not {"id", "name"}.issubset(set(partner_fields)):
            raise OdooError("Required Odoo partner fields unavailable.")
        partner_domain = [["name", "=ilike", company.name]]
        if company.enterprise_number and "vat" in partner_fields:
            pattern = "%" + "%".join(company.enterprise_number) + "%"
            partner_domain = ["|", *partner_domain, ["vat", "ilike", pattern]]
        if host and "website" in partner_fields:
            partner_domain = [
                "|",
                *partner_domain,
                ["website", "ilike", host.removeprefix("www.")],
            ]
        partners = self.call(
            "res.partner",
            "search_read",
            {
                "domain": partner_domain,
                "fields": (
                    ["id", "name"]
                    + (["vat"] if "vat" in partner_fields else [])
                    + (["active"] if "active" in partner_fields else [])
                ),
                "limit": 51,
                "context": {"active_test": False},
            },
        )
        if not isinstance(partners, list) or len(partners) > 50:
            raise OdooError("Duplicate lookup incomplete.")
        for row in partners:
            if (
                not isinstance(row, dict)
                or not isinstance(row.get("id"), int)
                or not isinstance(row.get("name"), str)
            ):
                raise OdooError("Invalid duplicate lookup response.")
            vat = row.get("vat")
            exact = bool(
                company.enterprise_number
                and isinstance(vat, str)
                and re.fullmatch(r"(?:BE)?[0-9 .-]+", vat.strip(), re.IGNORECASE)
                and re.sub(r"\D", "", vat) == company.enterprise_number
            )
            result.append(
                {
                    "id": row["id"],
                    "name": row["name"],
                    "model": "res.partner",
                    "exact_vat": exact,
                    "active": row.get("active")
                    if isinstance(row.get("active"), bool)
                    else None,
                }
            )
        return result

    def tag_ids(self, analysis):
        data = analysis.response_data
        selected = data.get("selected_campaigns")
        hypotheses = data.get("commercial_hypotheses")
        if not isinstance(selected, list) or not isinstance(hypotheses, dict):
            raise OdooError("Campaign evidence is unavailable.")
        opportunities = hypotheses.get("campaign_opportunities")
        if not isinstance(opportunities, list):
            raise OdooError("Campaign opportunities are unavailable.")
        if any(not isinstance(item, dict) for item in opportunities):
            raise OdooError("Campaign opportunities are invalid.")
        campaigns = [item.get("campaign") for item in opportunities]
        mapping = settings.ODOO_CAMPAIGN_TAGS
        if any(
            not isinstance(segment, str)
            or segment not in mapping
            or segment not in selected
            for segment in campaigns
        ):
            raise OdooError("Campaign tag mapping is incomplete.")
        names = {settings.ODOO_AGENT_TAG, *(mapping[segment] for segment in campaigns)}
        if any(not isinstance(name, str) or not name.strip() for name in names):
            raise OdooError("Odoo tag mapping is invalid.")
        if "tag_ids" not in self.fields("crm.lead"):
            raise OdooError("Odoo lead tags are unavailable.")
        rows = self.call(
            "crm.tag",
            "search_read",
            {
                "domain": [["name", "in", list(names)]],
                "fields": ["id", "name"],
                "limit": 100,
            },
        )
        if not isinstance(rows, list) or len(rows) != len(names):
            raise OdooError("Required Odoo tags are missing or ambiguous.")
        if (
            any(
                not isinstance(row, dict)
                or not isinstance(row.get("id"), int)
                or row.get("name") not in names
                for row in rows
            )
            or {row["name"] for row in rows} != names
        ):
            raise OdooError("Required Odoo tags are missing or ambiguous.")
        return sorted(row["id"] for row in rows)

    def assignment(self):
        fields = self.fields("crm.lead")
        result = {}
        for field, model, configured in (
            ("team_id", "crm.team", settings.ODOO_TEAM_ID),
            ("user_id", "res.users", settings.ODOO_SALES_USER_ID),
        ):
            if not configured:
                continue
            if (
                field not in fields
                or not str(configured).isdigit()
                or int(configured) < 1
            ):
                raise OdooError("Configured Odoo assignment is invalid.")
            record_id = int(configured)
            rows = self.call(
                model,
                "search_read",
                {"domain": [["id", "=", record_id]], "fields": ["id"], "limit": 1},
            )
            if (
                not isinstance(rows, list)
                or len(rows) != 1
                or rows[0] != {"id": record_id}
            ):
                raise OdooError("Configured Odoo assignment is unavailable.")
            result[field] = record_id
        return result

    def reconcile(self, marker):
        if not {"id", "description"}.issubset(set(self.fields("crm.lead"))):
            raise OdooError("Required reconciliation fields unavailable.")
        rows = self.call(
            "crm.lead",
            "search_read",
            {
                "domain": [["description", "ilike", marker]],
                "fields": ["id", "description"],
                "limit": 2,
                "context": {"active_test": False},
            },
        )
        if not isinstance(rows, list) or len(rows) != 1:
            return None
        row = rows[0]
        if (
            not isinstance(row, dict)
            or not isinstance(row.get("id"), int)
            or not isinstance(row.get("description"), str)
            or not re.search(re.escape(marker), row["description"])
        ):
            return None
        return row["id"]

    def lead_url(self, odoo_id):
        return f"{self.url}/web#id={odoo_id}&model=crm.lead&view_type=form"
