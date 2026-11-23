from copy import deepcopy

from apps.campaigns.models import Campaign

BUYER_CONTEXT_EXCLUDES = [
    (
        r"\b(?:we help|we support|we implement|we integrate|we provide|"
        r"nous accompagnons|nous aidons|nous intégrons|nous proposons|"
        r"wij helpen|wij begeleiden|wij implementeren)\b"
        r".{0,100}\b(?:clients|customers|entreprises|bedrijven|klanten)\b"
    ),
]
NEGATION_EXCLUDES = [
    (
        r"\b(?:do not|don't|never|not currently|no longer)\b.{0,100}"
        r"\b(?:use|using|implement|install|migrate|need|looking for|"
        r"open|opening|expand|expanding|launch|launching|integrate|"
        r"integrating|recruit|recruiting)\b"
    ),
    (
        r"\b(?:not|without)\b.{0,100}"
        r"\b(?:using|implementing|installing|migrating|looking for|"
        r"opening|expanding|launching|integrating|recruiting)\b"
    ),
    (
        r"\b(?:ne\s+\w+\s+pas|ne\s+\w+\s+jamais|n'utilisons pas|"
        r"n'avons pas besoin)\b.{0,100}\b(?:odoo|erp|rfid|stock|caisse|"
        r"traçabilité|intégrateur|magasin|recrutement)\b"
    ),
    (
        r"\b(?:niet|geen)\b.{0,100}"
        r"\b(?:gebruiken|gebruikt|implementeren|nodig|zoeken|openen|"
        r"uitbreiden|integreren|rekruteren|rfid|odoo|erp|integrator|winkel)\b"
    ),
]


def _rule(
    rule_id: str,
    category: str,
    classification: str,
    patterns: list[str],
    confidence: float,
    exclude_patterns: list[str] | None = None,
) -> dict[str, object]:
    return {
        "id": rule_id,
        "category": category,
        "classification": classification,
        "patterns": patterns,
        "exclude_patterns": exclude_patterns or [],
        "confidence": confidence,
    }


ODOO_RULES = [
    _rule("odoo-mention", "odoo_mention", "mention", [r"\bodoo\b"], 0.6),
    _rule(
        "odoo-usage-explicit",
        "odoo_usage",
        "usage",
        [
            (
                r"\b(?:we|our company|nous|notre entreprise|wij|ons bedrijf)\b"
                r".{0,80}\b(?:use|using|utilise|utilisons|gebruikt|gebruiken)\b"
                r".{0,80}\bodoo\b"
            ),
            (
                r"\bodoo\b.{0,60}\b(?:is used by us|utilisé par notre entreprise|"
                r"wordt gebruikt door ons)\b"
            ),
        ],
        0.96,
        BUYER_CONTEXT_EXCLUDES + NEGATION_EXCLUDES,
    ),
    _rule(
        "odoo-hiring-explicit",
        "odoo_hiring",
        "hiring",
        [
            (
                r"\b(?:we are hiring|we are recruiting|recrutons|nous recrutons|"
                r"wij werven|vacature voor|offre d'emploi)\b.{0,100}"
                r"\b(?:odoo|erp)\b.{0,40}"
                r"\b(?:developer|consultant|développeur|ontwikkelaar|"
                r"specialist|spécialiste)\b"
            ),
            (
                r"\b(?:looking for|seeking|recherchons|à la recherche de|"
                r"wij zoeken)\b.{0,80}\b(?:odoo|erp)\b.{0,40}"
                r"\b(?:developer|consultant|développeur|ontwikkelaar|"
                r"specialist|spécialiste)\b"
            ),
            (
                r"\b(?:odoo|erp)\b.{0,80}"
                r"\b(?:developer|consultant|développeur|ontwikkelaar)\b"
                r".{0,80}\b(?:job|vacature|recruit|recrutement)\b"
            ),
        ],
        0.94,
        NEGATION_EXCLUDES,
    ),
    _rule(
        "erp-migration-explicit",
        "erp_migration",
        "project",
        [
            (
                r"\b(?:we are migrating|plan to migrate|migration project|"
                r"erp migration|nous migrons|projet de migration|"
                r"migratieproject|migreren naar)\b.{0,100}"
                r"\b(?:erp|odoo|sap|system|systeem)\b"
            ),
            (
                r"\b(?:erp|odoo|sap)\b.{0,100}"
                r"\b(?:migration|migratie|migrating|migrons|migreren)\b"
            ),
        ],
        0.93,
        BUYER_CONTEXT_EXCLUDES + NEGATION_EXCLUDES,
    ),
    _rule(
        "integrator-search-explicit",
        "integrator_search",
        "need",
        [
            (
                r"\b(?:looking for|seeking|recherche|recherchons|cherchons|"
                r"op zoek naar|zoeken naar|wij zoeken)\b.{0,100}"
                r"\b(?:(?:a|an|un|une|een)\s+)?(?:odoo.{0,30})?"
                r"(?:integrator|integrateur|intégrateur|partner|prestataire)\b"
            ),
            (
                r"\b(?:need|besoin|nodig)\b.{0,60}"
                r"\b(?:odoo.{0,30})?"
                r"(?:integrator|integrateur|intégrateur|partner|prestataire)\b"
            ),
        ],
        0.95,
        [
            *NEGATION_EXCLUDES,
            (
                r"\b(?:we are|nous sommes|wij zijn)\s+(?:an?\s+)?"
                r"(?:odoo\s+)?(?:integrator|integrateur|intégrateur|"
                r"partner|prestataire)\b"
            ),
            *BUYER_CONTEXT_EXCLUDES,
        ],
    ),
]

RETAIL_RULES = [
    _rule(
        "store-opening-announced",
        "store_opening",
        "project",
        [
            (
                r"\b(?:we are opening|opening our|opening a new store|"
                r"new store opening|nous ouvrons|ouvrons un nouveau magasin|"
                r"ouverture de notre magasin|wij openen|"
                r"opening van onze winkel)\b"
            ),
        ],
        0.92,
        BUYER_CONTEXT_EXCLUDES + NEGATION_EXCLUDES,
    ),
    _rule(
        "retail-expansion-announced",
        "retail_expansion",
        "project",
        [
            (
                r"\b(?:expanding our (?:store|retail) network|"
                r"developing our store network|développons notre réseau de magasins|"
                r"développement de notre réseau|wij breiden ons winkelnetwerk uit|"
                r"uitbreiding van ons winkelnetwerk)\b"
            ),
        ],
        0.92,
        BUYER_CONTEXT_EXCLUDES + NEGATION_EXCLUDES,
    ),
    _rule(
        "pos-project-explicit",
        "pos_project",
        "project",
        [
            (
                r"\b(?:implementing|launching|planning|installing)\b"
                r".{0,60}\b(?:pos|point.of.sale|cash register)\b"
            ),
            (
                r"\b(?:projet|installation|déploiement)\b.{0,60}"
                r"\b(?:caisse|pos|point de vente)\b"
            ),
            (
                r"\b(?:project|implementatie|installatie)\b.{0,60}"
                r"\b(?:kassa|pos|point.of.sale)\b"
            ),
        ],
        0.91,
        BUYER_CONTEXT_EXCLUDES + NEGATION_EXCLUDES,
    ),
    _rule(
        "inventory-project-explicit",
        "inventory_project",
        "project",
        [
            (
                r"\b(?:implementing|launching|planning)\b.{0,60}"
                r"\b(?:inventory management|stock management)\b"
            ),
            (
                r"\b(?:projet|mise en place|déploiement)\b.{0,60}"
                r"\b(?:gestion de stock|gestion des stocks)\b"
            ),
            (
                r"\b(?:project|implementatie|invoering)\b.{0,60}"
                r"\b(?:voorraadbeheer|voorraad management)\b"
            ),
        ],
        0.91,
        BUYER_CONTEXT_EXCLUDES + NEGATION_EXCLUDES,
    ),
    _rule(
        "ecommerce-integration-explicit",
        "ecommerce_integration",
        "project",
        [
            (
                r"\b(?:integrating|integration of|connect)\b.{0,60}"
                r"\b(?:our|the)\b.{0,30}\b(?:webshop|e-commerce|online store)\b"
            ),
            (
                r"\b(?:intégration|connecter|relier)\b.{0,60}"
                r"\b(?:notre|nos)\b.{0,30}"
                r"\b(?:e-commerce|boutique en ligne|site marchand)\b"
            ),
            (
                r"\b(?:koppeling|integratie|verbinden)\b.{0,60}"
                r"\b(?:onze|ons)\b.{0,30}\b(?:webshop|e-commerce|webwinkel)\b"
            ),
        ],
        0.9,
        BUYER_CONTEXT_EXCLUDES + NEGATION_EXCLUDES,
    ),
]

INDUSTRY_RULES = [
    _rule(
        "rfid-project-explicit",
        "rfid_project",
        "project",
        [
            r"\b(?:implementing|deploying|installing|planning)\b.{0,60}\brfid\b",
            r"\b(?:rfid)\b.{0,60}\b(?:project|system|tracking|implementation)\b",
            r"\b(?:projet|déploiement|installation)\b.{0,60}\brfid\b",
            r"\b(?:rfid)\b.{0,60}\b(?:project|systeem|implementatie)\b",
        ],
        0.92,
        BUYER_CONTEXT_EXCLUDES + NEGATION_EXCLUDES,
    ),
    _rule(
        "traceability-project-explicit",
        "traceability_project",
        "project",
        [
            (
                r"\b(?:implementing|deploying|planning)\b.{0,60}"
                r"\b(?:traceability|traceerbaarheid)\b"
            ),
            (
                r"\b(?:projet|mise en place|déploiement)\b.{0,60}"
                r"\b(?:traçabilité|traçabilite)\b"
            ),
        ],
        0.91,
        BUYER_CONTEXT_EXCLUDES + NEGATION_EXCLUDES,
    ),
    _rule(
        "warehouse-project-explicit",
        "warehouse_project",
        "project",
        [
            (
                r"\b(?:implementing|planning|modernizing)\b.{0,60}"
                r"\b(?:warehouse|warehouse management|wms)\b"
            ),
            (
                r"\b(?:projet|modernisation|mise en place)\b.{0,60}"
                r"\b(?:entrepôt|gestion d'entrepôt|wms)\b"
            ),
            (
                r"\b(?:project|implementatie|modernisering)\b.{0,60}"
                r"\b(?:magazijn|warehouse|wms)\b"
            ),
        ],
        0.91,
        BUYER_CONTEXT_EXCLUDES + NEGATION_EXCLUDES,
    ),
    _rule(
        "manufacturing-erp-explicit",
        "manufacturing_erp",
        "project",
        [
            (
                r"\b(?:implementing|planning|selecting)\b.{0,60}\b(?:erp)\b"
                r".{0,60}\b(?:production|manufacturing)\b"
            ),
            (
                r"\b(?:erp)\b.{0,60}\b(?:production|manufacturing)\b"
                r".{0,60}\b(?:project|implementation|migration)\b"
            ),
            (
                r"\b(?:projet|déploiement|mise en place)\b.{0,60}\b(?:erp)\b"
                r".{0,60}\b(?:production|fabrication)\b"
            ),
            (
                r"\b(?:project|implementatie)\b.{0,60}\b(?:erp)\b"
                r".{0,60}\b(?:productie|fabricage)\b"
            ),
        ],
        0.92,
        BUYER_CONTEXT_EXCLUDES + NEGATION_EXCLUDES,
    ),
    _rule(
        "barcode-project-explicit",
        "barcode_project",
        "project",
        [
            (
                r"\b(?:implementing|deploying|planning)\b.{0,60}"
                r"\b(?:barcodes?|barcode system)\b"
            ),
            (
                r"\b(?:projet|déploiement|mise en place)\b.{0,60}"
                r"\b(?:codes.barres|code.barres)\b"
            ),
            (
                r"\b(?:project|implementatie|invoering)\b.{0,60}"
                r"\b(?:barcodes?|barcodesysteem)\b"
            ),
        ],
        0.9,
        BUYER_CONTEXT_EXCLUDES + NEGATION_EXCLUDES,
    ),
]

DEFAULT_RULES_BY_SEGMENT = {
    Campaign.Segment.ODOO: ODOO_RULES,
    Campaign.Segment.RETAIL: RETAIL_RULES,
    Campaign.Segment.INDUSTRY: INDUSTRY_RULES,
}


def default_signal_config(segment: str) -> dict[str, list[dict[str, object]]]:
    return {"rules": deepcopy(DEFAULT_RULES_BY_SEGMENT[segment])}
