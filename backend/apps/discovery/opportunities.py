import re
from dataclasses import dataclass

from apps.discovery.website_enrichment import EnrichmentFact


@dataclass(frozen=True)
class OpportunityAssessment:
    opportunity_type: str
    observed_fact: str
    expressed_need: str
    commercial_hypothesis: str


@dataclass(frozen=True)
class CommercialPotentialAssessment:
    score: int
    band: str
    campaign_scores: dict[str, int]
    components: tuple[dict[str, object], ...]
    reasons: tuple[str, ...]


_PROVIDER_TERMS = re.compile(
    r"\b(?:odoo\s+(?:(?:integration|implementation)\s+)?"
    r"(?:partner|integrator|consultant|services?)|"
    r"(?:intégrateur|integrateur|partenaire|consultant)\s+odoo|"
    r"(?:rfid|pos)\s+(?:solution|system|provider|services?))\b",
    re.IGNORECASE,
)
_REQUEST_TERMS = (
    r"\b(?:looking for|seeking|searching for|need|needs|require|"
    r"recherche|recherchons|cherche|cherchons|besoin de|"
    r"op zoek naar|zoekt|zoeken|gezocht)\b"
)
_ODOO_TARGET = r"\b(?:odoo|erp|integrat(?:ion|eur|ing)|syst[eè]me)\b"
_ODOO_HIRING = re.compile(
    r"\b(?:hiring|recruiting|recruitment|recrute|recrutement|"
    r"vacature|vacatures|recrutement)\b.{0,90}\b(?:odoo|erp)\b|"
    r"\b(?:odoo|erp)\b.{0,90}\b(?:hiring|recruiting|recruitment|"
    r"recrute|recrutement|vacature|vacatures)\b",
    re.IGNORECASE,
)
_ODOO_PROJECT = re.compile(
    r"\b(?:migration|migrate|migrating|deployment|deploying|"
    r"implementation|implementing|int[eé]gration|d[eé]ploiement|"
    r"migration|migratie|implementatie)\b",
    re.IGNORECASE,
)
_RETAIL_EVENT = re.compile(
    r"\b(?:new store|opening (?:a |the )?(?:new )?store|store opening|"
    r"open(?:ing)? (?:a |the )?(?:new )?(?:shop|location)|"
    r"expansion|expanding|ouverture (?:d['’]un |de )?(?:nouveau )?"
    r"magasin|nouveau magasin|ouvrir un magasin|"
    r"nouvelle implantation|nieuwe winkel|winkelopening|"
    r"nieuwe vestiging|uitbreiding)\b",
    re.IGNORECASE,
)
_RETAIL_SYSTEM = re.compile(
    r"\b(?:pos|point of sale|point de vente|caisse|kassa|"
    r"inventory management|stock management|gestion de stock|"
    r"voorraadbeheer)\b",
    re.IGNORECASE,
)
_INDUSTRY_EVENT = re.compile(
    r"\b(?:rfid|traceability|traceability system|traçabilit[eé]|"
    r"traceerbaarheid|warehouse|entrep[oô]t|magazijn|"
    r"logistics automation|automatisation logistique|"
    r"logistieke automatisering)\b",
    re.IGNORECASE,
)
_PROJECT_CONTEXT = re.compile(
    r"\b(?:project|implement(?:ing|ation)?|deploy(?:ing|ment)?|"
    r"roll(?:ing)? out|launch(?:ing)?|install(?:ing|ation)?|"
    r"seeking|looking for|need|recherche|cherche|besoin|"
    r"op zoek|start(?:ing)?|opening|ouverture|nieuw|new)\b",
    re.IGNORECASE,
)
_REQUEST = re.compile(_REQUEST_TERMS, re.IGNORECASE)
_OPERATIONAL_EVIDENCE = re.compile(
    r"\b(?:stock|inventory|voorraad|warehouse|entrep[oô]t|magazijn|"
    r"production|fabrication|manufacturing|logistics|logistique|"
    r"distribution|grossiste|groothandel|supply chain)\b",
    re.IGNORECASE,
)
_TECHNOLOGY_EVIDENCE = re.compile(
    r"\b(?:odoo|erp|pos|point of sale|caisse|kassa|rfid|barcode|"
    r"code-barres|traçabilit[eé]|traceability|traceerbaarheid)\b",
    re.IGNORECASE,
)
_MULTI_SITE_EVIDENCE = re.compile(
    r"\b(?:multiple (?:stores|shops|locations|sites)|several (?:stores|shops)|"
    r"plusieurs magasins|plusieurs sites|meerdere winkels|verschillende vestigingen|"
    r"our stores|nos magasins|onze winkels)\b",
    re.IGNORECASE,
)
_MANUFACTURING_NACE = frozenset(f"{value:02d}" for value in range(10, 34))
_LOGISTICS_NACE_PREFIXES = (
    "492",
    "494",
    "502",
    "504",
    "512",
    "521",
    "5222",
    "5223",
    "5224",
    "5229",
    "531",
    "532",
)
_OPERATIONAL_NACE = _MANUFACTURING_NACE | {"46"}


def is_logistics_nace_code(code: str) -> bool:
    normalized = re.sub(r"\D", "", str(code))
    return any(normalized.startswith(prefix) for prefix in _LOGISTICS_NACE_PREFIXES)


def assess_commercial_potential(
    nace_codes: list[str] | tuple[str, ...],
    facts: tuple[EnrichmentFact, ...],
) -> CommercialPotentialAssessment:
    nace_prefixes = {
        re.sub(r"\D", "", str(code))[:2]
        for code in nace_codes
        if re.sub(r"\D", "", str(code))
    }
    logistics_codes = sorted(
        code for code in nace_codes if is_logistics_nace_code(code)
    )
    operational_facts = [
        fact for fact in facts if _OPERATIONAL_EVIDENCE.search(fact.excerpt)
    ]
    technology_facts = [
        fact for fact in facts if _TECHNOLOGY_EVIDENCE.search(fact.excerpt)
    ]
    multi_site_facts = [
        fact for fact in facts if _MULTI_SITE_EVIDENCE.search(fact.excerpt)
    ]
    operation_points = (
        25
        if nace_prefixes & _OPERATIONAL_NACE or logistics_codes
        else (15 if "47" in nace_prefixes else 0)
    )
    web_operation_points = 15 if operational_facts else 0
    technology_points = 10 if technology_facts else 0
    multi_site_points = 10 if multi_site_facts else 0
    campaign_fit = {
        "odoo": 35
        if nace_prefixes & _OPERATIONAL_NACE
        else (20 if "47" in nace_prefixes else 0),
        "retail": 40 if "47" in nace_prefixes else 0,
        "industry": 40 if nace_prefixes & _MANUFACTURING_NACE or logistics_codes else 0,
    }
    components = (
        {
            "component": "sector_fit",
            "points_by_campaign": campaign_fit,
            "evidence": sorted(nace_prefixes),
            "reason": (
                "BCE NACE codes support campaign-specific sector fit."
                if any(campaign_fit.values())
                else "No target-sector NACE code was available."
            ),
        },
        {
            "component": "operational_complexity",
            "points": operation_points,
            "evidence": sorted(
                (nace_prefixes & _OPERATIONAL_NACE) | set(logistics_codes)
            ),
            "reason": (
                "Manufacturing, wholesale, logistics, or retail NACE activity "
                "suggests operational complexity, not purchase intent."
                if operation_points
                else "No operationally complex target activity was evidenced."
            ),
        },
        {
            "component": "website_operations",
            "points": web_operation_points,
            "evidence": [fact.source_url for fact in operational_facts[:5]],
            "reason": (
                "A public page mentions inventory, production, distribution, or "
                "logistics."
                if operational_facts
                else "No operational detail was extracted from consulted pages."
            ),
        },
        {
            "component": "technology_alignment",
            "points": technology_points,
            "evidence": [fact.source_url for fact in technology_facts[:5]],
            "reason": (
                "A public page mentions a relevant ERP, POS, RFID, or traceability "
                "technology."
                if technology_facts
                else "No relevant technology mention was extracted."
            ),
        },
        {
            "component": "multi_site_evidence",
            "points": multi_site_points,
            "evidence": [fact.source_url for fact in multi_site_facts[:5]],
            "reason": (
                "A public page explicitly indicates multiple sites or stores."
                if multi_site_facts
                else "No explicit multi-site evidence was extracted."
            ),
        },
    )
    campaign_scores = {
        campaign: min(
            100,
            fit
            + operation_points
            + web_operation_points
            + technology_points
            + multi_site_points,
        )
        for campaign, fit in campaign_fit.items()
    }
    score = max(campaign_scores.values(), default=0)
    band = "high" if score >= 70 else "medium" if score >= 40 else "low"
    reasons = tuple(
        str(component["reason"]) for component in components if component["reason"]
    )
    return CommercialPotentialAssessment(
        score=score,
        band=band,
        campaign_scores=campaign_scores,
        components=components,
        reasons=reasons,
    )


class OpportunityDetection:
    def detect(
        self,
        campaign: str,
        facts: tuple[EnrichmentFact, ...],
    ) -> tuple[OpportunityAssessment | None, bool]:
        assessment, competitor, _ = self.explain(campaign, facts)
        return assessment, competitor

    def explain(
        self,
        campaign: str,
        facts: tuple[EnrichmentFact, ...],
    ) -> tuple[OpportunityAssessment | None, bool, list[dict[str, object]]]:
        excerpts = tuple(
            dict.fromkeys(
                fact.excerpt.strip() for fact in facts if fact.excerpt.strip()
            )
        )
        if not excerpts:
            return (
                None,
                False,
                [
                    {
                        "rule_id": f"{campaign}_extractable_fact",
                        "matched": False,
                        "reason": (
                            "No safe commercial fact was extracted from this page."
                        ),
                    }
                ],
            )
        full_text = " ".join(excerpts)
        if _PROVIDER_TERMS.search(full_text):
            return (
                None,
                True,
                [
                    {
                        "rule_id": "competitor_or_service_provider_exclusion",
                        "matched": True,
                        "reason": (
                            "The page appears to describe a provider or integrator."
                        ),
                    }
                ],
            )

        rules: list[dict[str, object]] = []
        for excerpt in excerpts:
            if campaign == "odoo":
                hiring_match = bool(_ODOO_HIRING.search(excerpt))
                target_match = bool(re.search(_ODOO_TARGET, excerpt, re.IGNORECASE))
                project_match = bool(
                    _ODOO_PROJECT.search(excerpt) or _REQUEST.search(excerpt)
                )
                assessment = self._odoo(excerpt)
                rules.extend(
                    [
                        {
                            "rule_id": "odoo_hiring",
                            "matched": hiring_match,
                            "reason": (
                                "ERP/Odoo recruitment is explicitly co-mentioned."
                                if hiring_match
                                else "No ERP/Odoo recruitment co-mention."
                            ),
                        },
                        {
                            "rule_id": "odoo_project_or_request",
                            "matched": bool(assessment and not hiring_match),
                            "reason": (
                                "ERP/Odoo is connected to project context or an "
                                "explicit request."
                                if assessment and not hiring_match
                                else (
                                    "No Odoo/ERP mention."
                                    if not target_match
                                    else "No project context or explicit request."
                                    if not project_match
                                    else "No qualifying Odoo/ERP project rule matched."
                                )
                            ),
                        },
                    ]
                )
            elif campaign == "retail":
                event_match = bool(_RETAIL_EVENT.search(excerpt))
                system_match = bool(_RETAIL_SYSTEM.search(excerpt))
                request_match = bool(_REQUEST.search(excerpt))
                assessment = self._retail(excerpt)
                rules.extend(
                    [
                        {
                            "rule_id": "retail_expansion_event",
                            "matched": event_match,
                            "reason": (
                                "A store opening or expansion event is mentioned."
                                if event_match
                                else "No store-opening or expansion event."
                            ),
                        },
                        {
                            "rule_id": "retail_system_request",
                            "matched": bool(
                                not event_match and system_match and request_match
                            ),
                            "reason": (
                                "A POS/stock system is paired with an explicit request."
                                if not event_match and system_match and request_match
                                else (
                                    "POS/stock is mentioned without an explicit "
                                    "request."
                                    if system_match and not request_match
                                    else "No qualifying POS/stock system request."
                                )
                            ),
                        },
                    ]
                )
            elif campaign == "industry":
                technology_match = bool(_INDUSTRY_EVENT.search(excerpt))
                project_match = bool(_PROJECT_CONTEXT.search(excerpt))
                assessment = self._industry(excerpt)
                rules.append(
                    {
                        "rule_id": "industry_technology_project",
                        "matched": bool(assessment),
                        "reason": (
                            "Relevant industrial technology or logistics activity "
                            "is linked to project context."
                            if assessment
                            else (
                                "No RFID, traceability, warehouse, or logistics topic."
                                if not technology_match
                                else "No project, request, or implementation context."
                                if not project_match
                                else (
                                    "No qualifying industrial opportunity rule matched."
                                )
                            )
                        ),
                    }
                )
            else:
                assessment = None
            if assessment:
                return assessment, False, rules
        return None, False, rules

    @staticmethod
    def _odoo(excerpt: str) -> OpportunityAssessment | None:
        if _ODOO_HIRING.search(excerpt):
            return OpportunityAssessment(
                opportunity_type="odoo_hiring",
                observed_fact=excerpt,
                expressed_need="",
                commercial_hypothesis=(
                    "Odoo hiring may indicate an internal ERP initiative; "
                    "it does not establish a purchase intention."
                ),
            )
        if not re.search(_ODOO_TARGET, excerpt, re.IGNORECASE):
            return None
        if not _ODOO_PROJECT.search(excerpt) and not _REQUEST.search(excerpt):
            return None
        explicit_need = excerpt if _REQUEST.search(excerpt) else ""
        return OpportunityAssessment(
            opportunity_type="odoo_project",
            observed_fact=excerpt,
            expressed_need=explicit_need,
            commercial_hypothesis=(
                "" if explicit_need else "ERP project may require integration support."
            ),
        )

    @staticmethod
    def _retail(excerpt: str) -> OpportunityAssessment | None:
        if _RETAIL_EVENT.search(excerpt):
            return OpportunityAssessment(
                opportunity_type=(
                    "retail_expansion"
                    if re.search(
                        r"\b(?:expansion|expanding|uitbreiding)\b", excerpt, re.I
                    )
                    else "retail_store_opening"
                ),
                observed_fact=excerpt,
                expressed_need="",
                commercial_hypothesis=(
                    "A new retail location may require POS and stock-system setup."
                ),
            )
        if _RETAIL_SYSTEM.search(excerpt) and _REQUEST.search(excerpt):
            return OpportunityAssessment(
                opportunity_type="retail_pos_stock",
                observed_fact=excerpt,
                expressed_need=excerpt,
                commercial_hypothesis="",
            )
        return None

    @staticmethod
    def _industry(excerpt: str) -> OpportunityAssessment | None:
        if not _INDUSTRY_EVENT.search(excerpt) or not _PROJECT_CONTEXT.search(excerpt):
            return None
        explicit_need = excerpt if _REQUEST.search(excerpt) else ""
        if re.search(r"\brfid\b", excerpt, re.I):
            opportunity_type = "industry_rfid"
        elif re.search(r"traceability|traçabilit[eé]|traceerbaarheid", excerpt, re.I):
            opportunity_type = "industry_traceability"
        elif re.search(r"warehouse|entrep[oô]t|magazijn", excerpt, re.I):
            opportunity_type = "industry_warehouse"
        else:
            opportunity_type = "industry_logistics"
        return OpportunityAssessment(
            opportunity_type=opportunity_type,
            observed_fact=excerpt,
            expressed_need=explicit_need,
            commercial_hypothesis=(
                ""
                if explicit_need
                else (
                    "The announced project may require traceability or "
                    "logistics integration."
                )
            ),
        )
