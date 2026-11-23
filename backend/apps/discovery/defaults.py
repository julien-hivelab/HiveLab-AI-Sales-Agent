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
        "include_keywords_by_language": {
            "fr": [
                "utilise Odoo",
                "recrutement Odoo",
                "migration ERP",
                "intégration ERP",
            ],
            "nl": ["Odoo gebruiken", "Odoo vacature", "ERP-migratie", "ERP-integratie"],
            "en": ["uses Odoo", "Odoo hiring", "ERP migration", "ERP integration"],
        },
        "exclude_keywords": [],
        "query_templates": [
            '"{keyword}" "{region}"',
            '"{keyword}" "{region}" "{language}"',
        ],
        "query_templates_by_language": {
            "fr": ['"{keyword}" {region}', '"{keyword}" entreprise {region}'],
            "nl": ['"{keyword}" {region}', '"{keyword}" bedrijf {region}'],
            "en": ['"{keyword}" {region}', '"{keyword}" company {region}'],
        },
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
        "include_keywords_by_language": {
            "fr": [
                "ouverture magasin",
                "réseau de distribution",
                "point de vente POS",
                "gestion stock",
            ],
            "nl": [
                "winkelopening",
                "distributienetwerk",
                "kassasysteem",
                "voorraadbeheer",
            ],
            "en": [
                "store opening",
                "retail network expansion",
                "point of sale POS",
                "inventory management",
            ],
        },
        "exclude_keywords": [],
        "query_templates": [
            '"{keyword}" "{region}"',
            '"{keyword}" "{region}" "{language}"',
        ],
        "query_templates_by_language": {
            "fr": ['"{keyword}" {region}', '"{keyword}" magasin {region}'],
            "nl": ['"{keyword}" {region}', '"{keyword}" winkel {region}'],
            "en": ['"{keyword}" {region}', '"{keyword}" retail {region}'],
        },
        "languages": ["fr", "nl", "en"],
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
        "include_keywords_by_language": {
            "fr": [
                "traçabilité",
                "RFID",
                "gestion entrepôt",
                "production logistique",
            ],
            "nl": [
                "traceerbaarheid",
                "RFID",
                "magazijnbeheer",
                "productie logistiek",
            ],
            "en": [
                "traceability",
                "RFID",
                "warehouse management",
                "production logistics",
            ],
        },
        "exclude_keywords": [],
        "query_templates": [
            '"{keyword}" "{region}"',
            '"{keyword}" "{region}" "{language}"',
        ],
        "query_templates_by_language": {
            "fr": ['"{keyword}" {region}', '"{keyword}" industrie {region}'],
            "nl": ['"{keyword}" {region}', '"{keyword}" industrie {region}'],
            "en": ['"{keyword}" {region}', '"{keyword}" industry {region}'],
        },
        "languages": ["fr", "nl", "en"],
    },
}


def default_discovery_config(segment: str) -> dict[str, object]:
    return deepcopy(DEFAULT_DISCOVERY_CONFIGS[segment])
