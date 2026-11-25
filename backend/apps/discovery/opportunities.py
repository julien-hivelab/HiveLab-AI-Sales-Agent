import re
from dataclasses import dataclass

from apps.discovery.website_enrichment import EnrichmentFact


@dataclass(frozen=True)
class OpportunityAssessment:
    opportunity_type: str
    observed_fact: str
    expressed_need: str
    commercial_hypothesis: str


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


class OpportunityDetection:
    def detect(
        self,
        campaign: str,
        facts: tuple[EnrichmentFact, ...],
    ) -> tuple[OpportunityAssessment | None, bool]:
        excerpts = tuple(
            dict.fromkeys(
                fact.excerpt.strip() for fact in facts if fact.excerpt.strip()
            )
        )
        if not excerpts:
            return None, False
        full_text = " ".join(excerpts)
        if _PROVIDER_TERMS.search(full_text):
            return None, True

        for excerpt in excerpts:
            if campaign == "odoo":
                assessment = self._odoo(excerpt)
            elif campaign == "retail":
                assessment = self._retail(excerpt)
            elif campaign == "industry":
                assessment = self._industry(excerpt)
            else:
                assessment = None
            if assessment:
                return assessment, False
        return None, False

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
