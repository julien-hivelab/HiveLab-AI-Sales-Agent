from copy import deepcopy

DEFAULT_DISCOVERY_CONFIGS: dict[str, dict[str, object]] = {
    "odoo": {
        "regions": ["wallonia", "brussels"],
        "nace_codes": [],
        "sector_categories": [
            "professional_services",
            "manufacturing",
            "retail",
            "wholesale",
        ],
        "include_keywords": [
            "odoo",
            "erp migration",
            "erp integration",
            "erp development",
            "odoo vacature",
            "erp-migratie",
            "erp-integratie",
        ],
        "exclude_keywords": [],
        "query_templates": [
            '"{keyword}" "{region}"',
            '"{keyword}" "{region}" "{language}"',
        ],
        "languages": ["fr", "nl", "en"],
    },
    "retail": {
        "regions": ["wallonia", "brussels"],
        "nace_codes": [],
        "sector_categories": ["retail", "wholesale", "ecommerce"],
        "include_keywords": [
            "new store",
            "point of sale",
            "pos",
            "inventory",
            "omnichannel",
            "e-commerce",
            "ouverture magasin",
            "caisse",
            "stock",
            "winkelopening",
            "voorraad",
        ],
        "exclude_keywords": [],
        "query_templates": [
            '"{keyword}" "{region}"',
            '"{keyword}" "{region}" "{language}"',
        ],
        "languages": ["fr", "nl"],
    },
    "industry": {
        "regions": ["wallonia", "brussels"],
        "nace_codes": [],
        "sector_categories": ["manufacturing", "logistics", "warehousing"],
        "include_keywords": [
            "rfid",
            "traceability",
            "barcode",
            "warehouse",
            "manufacturing",
            "logistics",
            "traçabilité",
            "codes-barres",
            "entrepôt",
            "fabrication",
            "logistiek",
            "magazijn",
        ],
        "exclude_keywords": [],
        "query_templates": [
            '"{keyword}" "{region}"',
            '"{keyword}" "{region}" "{language}"',
        ],
        "languages": ["fr", "nl", "en"],
    },
}


def default_discovery_config(segment: str) -> dict[str, object]:
    return deepcopy(DEFAULT_DISCOVERY_CONFIGS[segment])
