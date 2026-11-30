import re
import unicodedata
from urllib.parse import urlsplit

from apps.discovery.website_enrichment import EnrichmentFact


def _fold(text: str) -> str:
    return "".join(
        character
        for character in unicodedata.normalize("NFKD", text.casefold())
        if not unicodedata.combining(character)
    )


_DIGITAL_CONTEXT = re.compile(
    r"\b(?:cookies?|statistiques?|statistics|donnees|data|"
    r"technical access|acces technique|web storage|local storage|"
    r"cloud|digital storage|stockage informatique)\b"
)
_LEGAL_CONTEXT = re.compile(
    r"\b(?:cookies?|privacy policy|politique de confidentialite|"
    r"conditions generales|terms and conditions|confidentiality)\b"
)
_OPERATION = re.compile(
    r"\b(?:stock|stocks|inventory|voorraad|warehouse|entrepot|magazijn|"
    r"production|fabrication|manufactur\w*|assembl\w*|logistiqu\w*|"
    r"logistics|distribution|distribut\w*|grossiste|wholesale|groothandel|"
    r"livraison\w*|deliver\w*|shipping|approvisionnement\w*|"
    r"traceability|tracabilite|traceerbaarheid|batch(?:es)?|lots?)\b"
)
_CHANNEL = re.compile(
    r"\b(?:b2b|b2c|e-?commerce|online (?:shop|store|boutique)|"
    r"boutique en ligne|vente en ligne|webshop|online winkel)\b"
)
_PRODUCT = re.compile(
    r"\b(?:our products|nos produits|onze producten|our product range|"
    r"notre gamme|nos formules|our formulas|marque belge)\b"
)
_NEGATION = re.compile(
    r"\b(?:no longer|does not|do not|not (?:offer|provide|produce|stock)|"
    r"ne (?:propose|proposons|produit|produisons|livre|livrons) pas|"
    r"geen (?:productie|voorraad))\b"
)
_GENERIC_OPERATION = re.compile(
    r"^(?:livraison(?: gratuite)?|service de livraison|"
    r"en rupture de stock|out of stock|free (?:delivery|shipping)|"
    r"service logistique|logistique)[.!]?$"
)
_MULTI_SITE = re.compile(
    r"\b(?:our (?:multiple|several) (?:stores|shops|locations)|"
    r"nos (?:plusieurs|differents) magasins|"
    r"onze (?:meerdere|verschillende) winkels)\b"
)
_GENERIC = {
    "products",
    "product",
    "produits",
    "nos produits",
    "services",
    "nos services",
    "our services",
    "our products",
    "boutique",
    "shop",
    "fabrication",
    "production",
}


def is_digital_storage_excerpt(excerpt: str) -> bool:
    text = _fold(excerpt)
    return bool(
        re.search(r"\b(?:stockage|stock|storage|inventory)\b", text)
        and _DIGITAL_CONTEXT.search(text)
    )


def operational_evidence(facts: tuple[EnrichmentFact, ...]) -> list[dict[str, str]]:
    evidence = []
    seen = set()
    for fact in facts:
        excerpt = fact.excerpt.strip()
        text = _fold(excerpt)
        parsed = urlsplit(fact.source_url)
        if (
            fact.category
            not in {
                "operations",
                "product_service",
                "sales_channel",
                "sector",
                "company_name",
                "establishment",
            }
            or parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or not excerpt
            or text in _GENERIC
            or _GENERIC_OPERATION.fullmatch(text)
            or "livraison offerte" in text
            or "son distributeur local" in text
            or _NEGATION.search(text)
            or re.search(r"/(?:notre-histoire|history|historique)(?:/|$)", parsed.path)
            or _LEGAL_CONTEXT.search(text)
            or is_digital_storage_excerpt(excerpt)
        ):
            continue
        dimension = ""
        if _MULTI_SITE.search(text):
            dimension = "multiple_sites"
        elif _OPERATION.search(text) and fact.category in {
            "operations",
            "product_service",
            "sales_channel",
            "sector",
        }:
            dimension = "operations"
        elif _CHANNEL.search(text):
            dimension = "sales_channel"
        elif (
            len(excerpt) >= 45
            and _PRODUCT.search(text)
            and fact.category
            in {
                "product_service",
                "company_name",
            }
        ):
            dimension = "product_range"
        if not dimension:
            continue
        key = (dimension, text)
        if key in seen:
            continue
        seen.add(key)
        evidence.append(
            {
                "dimension": dimension,
                "category": fact.category,
                "excerpt": excerpt[:1000],
                "source_url": fact.source_url,
                "verification_status": fact.verification_status,
            }
        )
    return evidence
