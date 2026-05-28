from __future__ import annotations

import asyncio
import base64
import json
import mimetypes
import re
from statistics import median
from decimal import Decimal, ROUND_HALF_UP
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote, quote_plus, urljoin, urlparse

import httpx
import requests
from bs4 import BeautifulSoup
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, HttpUrl
from pydantic_settings import BaseSettings, SettingsConfigDict
from requests_oauthlib import OAuth1


class Settings(BaseSettings):
    ollama_base_url: str = "http://host.docker.internal:11434"
    ollama_model: str = "gemma4:e4b"
    woocommerce_base_url: str = "http://host.docker.internal:8080"
    woocommerce_public_url: str = "http://localhost:8080"
    woocommerce_consumer_key: str | None = None
    woocommerce_consumer_secret: str | None = None
    wordpress_media_username: str | None = None
    wordpress_media_app_password: str | None = None

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")


settings = Settings()
APP_DIR = Path(__file__).resolve().parent
STATIC_DIR = APP_DIR / "static"
COMPETITOR_SOURCES_PATH = APP_DIR / "competitor_sources.json"
DEFAULT_VAT_PCT = Decimal("25.5")
PRICE_ROUNDING_STEP = Decimal("0.05")

app = FastAPI(
    title="Ollama Gemma WooCommerce Tool",
    version="0.1.0",
    description=(
        "FastAPI service that asks for product details, uses an Ollama Gemma model to "
        "draft WooCommerce-ready copy, and creates the product through the WooCommerce REST API."
    ),
)


class WooCredentials(BaseModel):
    base_url: HttpUrl | None = Field(
        default=None,
        description="Optional override for the WooCommerce request base URL.",
    )
    public_url: HttpUrl | None = Field(
        default=None,
        description="Optional override for the WooCommerce public store URL used for OAuth signing.",
    )
    consumer_key: str | None = Field(
        default=None,
        description="Optional override for the WooCommerce consumer key.",
    )
    consumer_secret: str | None = Field(
        default=None,
        description="Optional override for the WooCommerce consumer secret.",
    )
    media_username: str | None = Field(
        default=None,
        description="Optional WordPress username for media uploads.",
    )
    media_app_password: str | None = Field(
        default=None,
        description="Optional WordPress application password for media uploads.",
    )


class ProductCreateRequest(BaseModel):
    product_name: str = Field(..., min_length=2, description="The name of the product.")
    used_for: str = Field(
        ...,
        min_length=10,
        description="What problem the product solves or what it is used for.",
    )
    how_to_use: str = Field(
        ...,
        min_length=10,
        description="How the customer should use the product.",
    )
    price: Decimal | None = Field(default=None, gt=0, description="Regular product price.")
    purchase_price_vat0: Decimal | None = Field(
        default=None,
        gt=0,
        description="Optional purchase price excluding VAT.",
    )
    margin_pct: Decimal | None = Field(
        default=None,
        ge=0,
        description="Optional margin percentage used for price calculation.",
    )
    vat_pct: Decimal = Field(
        default=DEFAULT_VAT_PCT,
        ge=0,
        description="VAT percentage applied after margin calculation.",
    )
    inventory_qty: int = Field(..., ge=0, description="Inventory quantity to set in stock.")
    sku: str | None = Field(default=None, description="Optional SKU.")
    categories: list[str] = Field(
        default_factory=list,
        description="Optional category names. The service sends them as product categories by name.",
    )
    tags: list[str] = Field(default_factory=list, description="Optional tag names.")
    short_description: str | None = Field(
        default=None,
        description="Optional short description. If omitted, Gemma generates it.",
    )
    description: str | None = Field(
        default=None,
        description="Optional full description. If omitted, Gemma generates it.",
    )
    status: str = Field(
        default="draft",
        pattern="^(draft|publish|pending|private)$",
        description="WooCommerce product status.",
    )
    use_ai_copy: bool = Field(
        default=True,
        description="Whether to ask Ollama/Gemma to generate short and long descriptions.",
    )
    fallback_to_template: bool = Field(
        default=False,
        description="Use a deterministic fallback description when Ollama is unavailable or returns invalid output.",
    )
    credentials: WooCredentials | None = Field(
        default=None,
        description="Optional per-request WooCommerce credentials override.",
    )


class ProductCreateResponse(BaseModel):
    product_id: int
    product_permalink: str | None = None
    status: str
    ai_generated: bool
    fallback_used: bool = False
    vision_used: bool = False
    generation_error: str | None = None
    short_description: str
    description: str
    product_image_url: str | None = None
    pricing: PriceCalculationResponse | None = None
    woo_response: dict[str, Any]


class PriceCalculationRequest(BaseModel):
    purchase_price_vat0: Decimal = Field(..., gt=0, description="Purchase price excluding VAT.")
    margin_pct: Decimal = Field(..., ge=0, description="Margin percentage.")
    vat_pct: Decimal = Field(default=DEFAULT_VAT_PCT, ge=0, description="VAT percentage.")


class PriceCalculationResponse(BaseModel):
    purchase_price_vat0: Decimal
    margin_pct: Decimal
    vat_pct: Decimal
    sale_price_vat0: Decimal
    sale_price_vat: Decimal
    recommended_price: Decimal
    rounding_step: Decimal


class CompetitorPriceCheckRequest(BaseModel):
    query: str = Field(..., min_length=2, description="Search query, for example product name or model.")
    own_price: Decimal | None = Field(default=None, gt=0, description="Optional own price for comparison.")
    competitor_source_ids: list[str] | None = Field(
        default=None,
        description="Optional list of source IDs to query. Defaults to all configured sources.",
    )
    max_results_per_source: int = Field(default=5, ge=1, le=20)
    massive_drop_threshold_pct: Decimal = Field(
        default=Decimal("20"),
        gt=0,
        le=Decimal("95"),
        description="Alert threshold for unusually low competitor prices, as percent below median or own price.",
    )


class CompetitorPriceMatch(BaseModel):
    source_id: str
    source_name: str
    search_url: str
    product_name: str
    product_url: str | None = None
    price: Decimal
    currency: str = "EUR"
    availability: str | None = None
    match_score: float
    product_family: str | None = None
    size_cm: Decimal | None = None
    weight_g: Decimal | None = None
    variant_key: str | None = None


class CompetitorPriceAlert(BaseModel):
    type: str
    source_id: str
    source_name: str
    product_name: str
    variant_key: str | None = None
    product_family: str | None = None
    size_cm: Decimal | None = None
    weight_g: Decimal | None = None
    product_url: str | None = None
    price: Decimal
    reference_price: Decimal | None = None
    delta_pct: float | None = None
    message: str


class CompetitorPriceCheckResponse(BaseModel):
    query: str
    own_price: Decimal | None = None
    source_count: int
    result_count: int
    lowest_price: Decimal | None = None
    average_price: Decimal | None = None
    median_price: Decimal | None = None
    massive_drop_detected: bool = False
    results: list[CompetitorPriceMatch]
    variant_groups: list[dict[str, Any]]
    alerts: list[CompetitorPriceAlert]
    source_errors: dict[str, str]


class StoreProductSummary(BaseModel):
    id: int
    name: str
    sku: str | None = None
    price: Decimal | None = None
    stock_quantity: int | None = None
    status: str | None = None
    permalink: str | None = None
    categories: list[str] = Field(default_factory=list)


class StoreProductSearchResponse(BaseModel):
    items: list[StoreProductSummary]
    page: int
    per_page: int
    total: int | None = None
    total_pages: int | None = None


@dataclass
class ResolvedCredentials:
    base_url: str
    public_url: str
    consumer_key: str
    consumer_secret: str
    media_username: str | None
    media_app_password: str | None


@dataclass
class ProductImagePayload:
    filename: str
    content_type: str
    data: bytes


@dataclass
class CompetitorSource:
    id: str
    name: str
    search_url_template: str
    extractor: str


def build_prompt(request: ProductCreateRequest) -> str:
    return f"""
You are helping create a WooCommerce product listing.
Return valid JSON only with this shape:
{{
  "short_description": "<html paragraph or bullet list for short description>",
  "description": "<html with h2, p, and ul tags suitable for WooCommerce product content>"
}}

Constraints:
- Keep the short description under 320 characters.
- Write clear ecommerce copy.
- Mention the product name naturally.
- Include what it is used for and how to use it.
- Do not invent certifications, materials, or warranties.
- Use HTML only inside the string values.

Product name: {request.product_name}
Used for: {request.used_for}
How to use: {request.how_to_use}
Price: {request.price}
Inventory quantity: {request.inventory_qty}
Categories: {', '.join(request.categories) or 'None'}
Tags: {', '.join(request.tags) or 'None'}
""".strip()


def build_template_copy(request: ProductCreateRequest) -> tuple[str, str]:
    short_description = (
        f"<p>{request.product_name} is designed for {request.used_for.lower()} "
        f"and is ready to use with clear, simple setup.</p>"
    )
    description = (
        f"<h2>What is {request.product_name} used for?</h2>"
        f"<p>{request.product_name} is ideal for {request.used_for.lower()}.</p>"
        f"<h2>How to use it</h2>"
        f"<p>{request.how_to_use}</p>"
        f"<ul>"
        f"<li>Price: {request.price}</li>"
        f"<li>Available stock: {request.inventory_qty}</li>"
        f"</ul>"
    )
    return short_description, description


def load_competitor_sources() -> list[CompetitorSource]:
    raw_sources = json.loads(COMPETITOR_SOURCES_PATH.read_text(encoding="utf-8"))
    return [CompetitorSource(**item) for item in raw_sources]


def build_competitor_search_url(search_url_template: str, query: str) -> str:
    return search_url_template.format(query=quote_plus(query))


def tokenize_query(value: str) -> list[str]:
    return [token for token in re.findall(r"[a-z0-9]+", value.casefold()) if len(token) >= 3]


COMPETITOR_EXCLUSION_PHRASES = [
    "backpack",
    "reppu",
    "laukku",
    "sling pack",
    "sling",
    "bag",
    "lajitelma",
    "setti",
    "bundle",
    "starter kit",
    "kit",
    "pkt",
]


def calculate_match_score(query: str, title: str) -> float:
    query_tokens = tokenize_query(query)
    if not query_tokens:
        return 0.0

    title_tokens = set(tokenize_query(title))
    if not title_tokens:
        return 0.0

    matched_tokens = sum(1 for token in query_tokens if token in title_tokens)
    score = (matched_tokens / len(query_tokens)) * 100
    if query.casefold() in title.casefold():
        score = min(100.0, score + 20.0)
    return round(score, 2)


def measurements_match(query_value: Decimal | None, title_value: Decimal | None) -> bool:
    if query_value is None:
        return True
    if title_value is None:
        return False
    return query_value == title_value


def has_excluded_competitor_phrase(query: str, title: str) -> bool:
    query_text = query.casefold()
    title_text = title.casefold()
    return any(phrase in title_text and phrase not in query_text for phrase in COMPETITOR_EXCLUSION_PHRASES)


def is_competitor_title_match(query: str, title: str) -> bool:
    query_tokens = tokenize_query(query)
    if not query_tokens:
        return False

    if has_excluded_competitor_phrase(query, title):
        return False

    query_size_cm = extract_variant_measurement(query, "cm")
    title_size_cm = extract_variant_measurement(title, "cm")
    if not measurements_match(query_size_cm, title_size_cm):
        return False

    query_weight_g = extract_variant_measurement(query, "g")
    title_weight_g = extract_variant_measurement(title, "g")
    if not measurements_match(query_weight_g, title_weight_g):
        return False

    title_tokens = set(tokenize_query(title))
    matched_tokens = sum(1 for token in query_tokens if token in title_tokens)
    if len(query_tokens) == 1:
        return matched_tokens >= 1

    required_matches = len(query_tokens) if len(query_tokens) <= 2 else len(query_tokens) - 1
    return matched_tokens >= required_matches


def parse_price_decimal(value: str | int | float | Decimal | None) -> Decimal | None:
    if value is None:
        return None
    if isinstance(value, Decimal):
        return value.quantize(Decimal("0.01"))
    if isinstance(value, (int, float)):
        return Decimal(str(value)).quantize(Decimal("0.01"))

    text = str(value).replace("\xa0", " ")
    match = re.search(r"\d[\d\s.,]*", text)
    if not match:
        return None

    number = match.group(0).replace(" ", "")
    if "," in number and "." in number:
        if number.rfind(",") > number.rfind("."):
            number = number.replace(".", "").replace(",", ".")
        else:
            number = number.replace(",", "")
    elif "," in number:
        number = number.replace(".", "").replace(",", ".")

    try:
        return Decimal(number).quantize(Decimal("0.01"))
    except Exception:
        return None


def quantize_money(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def round_to_price_step(value: Decimal, step: Decimal = PRICE_ROUNDING_STEP) -> Decimal:
    scaled = (value / step).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    return quantize_money(scaled * step)


def calculate_price_details(
    purchase_price_vat0: Decimal,
    margin_pct: Decimal,
    vat_pct: Decimal = DEFAULT_VAT_PCT,
) -> PriceCalculationResponse:
    normalized_purchase_price = quantize_money(purchase_price_vat0)
    normalized_margin_pct = quantize_money(margin_pct)
    normalized_vat_pct = quantize_money(vat_pct)

    sale_price_vat0 = quantize_money(
        normalized_purchase_price * (Decimal("1") + (normalized_margin_pct / Decimal("100")))
    )
    sale_price_vat = quantize_money(
        sale_price_vat0 * (Decimal("1") + (normalized_vat_pct / Decimal("100")))
    )
    recommended_price = round_to_price_step(sale_price_vat)

    return PriceCalculationResponse(
        purchase_price_vat0=normalized_purchase_price,
        margin_pct=normalized_margin_pct,
        vat_pct=normalized_vat_pct,
        sale_price_vat0=sale_price_vat0,
        sale_price_vat=sale_price_vat,
        recommended_price=recommended_price,
        rounding_step=PRICE_ROUNDING_STEP,
    )


def resolve_product_request_pricing(request: ProductCreateRequest) -> PriceCalculationResponse | None:
    has_purchase_price = request.purchase_price_vat0 is not None
    has_margin = request.margin_pct is not None

    if has_purchase_price != has_margin:
        raise HTTPException(
            status_code=422,
            detail="Provide both purchase_price_vat0 and margin_pct when using the price calculator.",
        )

    if has_purchase_price and has_margin:
        pricing = calculate_price_details(
            request.purchase_price_vat0,
            request.margin_pct,
            request.vat_pct,
        )
        request.price = pricing.recommended_price
        return pricing

    if request.price is None:
        raise HTTPException(
            status_code=422,
            detail="Provide either price or both purchase_price_vat0 and margin_pct.",
        )

    request.price = quantize_money(request.price)
    return None


def average_decimal(values: list[Decimal]) -> Decimal | None:
    if not values:
        return None
    total = sum(values, Decimal("0"))
    return (total / Decimal(len(values))).quantize(Decimal("0.01"))


def median_decimal(values: list[Decimal]) -> Decimal | None:
    if not values:
        return None
    return Decimal(str(median(values))).quantize(Decimal("0.01"))


def extract_text_price(container: Any) -> Decimal | None:
    price_selectors = [
        ".price",
        ".price-item",
        ".money",
        ".woocommerce-Price-amount",
        "[data-product-price]",
    ]
    for selector in price_selectors:
        for node in container.select(selector):
            price = parse_price_decimal(node.get_text(" ", strip=True))
            if price is not None:
                return price

    for text in container.stripped_strings:
        if "€" not in text and "eur" not in text.casefold():
            continue
        price = parse_price_decimal(text)
        if price is not None:
            return price
    return None


def normalize_decimal_token(raw_value: str) -> Decimal | None:
    try:
        return Decimal(raw_value.replace(",", ".")).quantize(Decimal("0.01"))
    except Exception:
        return None


def extract_variant_measurement(name: str, unit: str) -> Decimal | None:
    match = re.search(rf"(\d+(?:[.,]\d+)?)\s*{unit}\b", name, flags=re.IGNORECASE)
    if match is None:
        return None
    return normalize_decimal_token(match.group(1))


def normalize_product_family(name: str) -> str:
    family = re.sub(r"\b\d+(?:[.,]\d+)?\s*(?:cm|g)\b", " ", name, flags=re.IGNORECASE)
    family = re.sub(r"\s+", " ", family)
    return family.strip()


def build_variant_key(product_family: str, size_cm: Decimal | None, weight_g: Decimal | None) -> str | None:
    if not product_family:
        return None

    tokens = [product_family.casefold()]
    if size_cm is not None:
        tokens.append(f"{size_cm.quantize(Decimal('0.01')).normalize()}cm")
    elif weight_g is not None:
        tokens.append(f"{weight_g.quantize(Decimal('0.01')).normalize()}g")
    return "|".join(tokens)


def build_match(
    source: CompetitorSource,
    search_url: str,
    query: str,
    product_name: str,
    price: Decimal | None,
    *,
    product_url: str | None = None,
    availability: str | None = None,
) -> CompetitorPriceMatch | None:
    cleaned_name = product_name.strip()
    if not cleaned_name or price is None:
        return None

    if not is_competitor_title_match(query, cleaned_name):
        return None

    score = calculate_match_score(query, cleaned_name)
    if score <= 0:
        return None

    size_cm = extract_variant_measurement(cleaned_name, "cm")
    weight_g = extract_variant_measurement(cleaned_name, "g")
    product_family = normalize_product_family(cleaned_name) or None
    variant_key = build_variant_key(product_family or "", size_cm, weight_g)

    return CompetitorPriceMatch(
        source_id=source.id,
        source_name=source.name,
        search_url=search_url,
        product_name=cleaned_name,
        product_family=product_family,
        size_cm=size_cm,
        weight_g=weight_g,
        variant_key=variant_key,
        product_url=product_url,
        price=price,
        availability=availability,
        match_score=score,
    )


def build_variant_groups(results: list[CompetitorPriceMatch]) -> list[dict[str, Any]]:
    grouped: dict[str, list[CompetitorPriceMatch]] = {}
    for result in results:
        key = result.variant_key or result.product_family or result.product_name.casefold()
        grouped.setdefault(key, []).append(result)

    groups: list[dict[str, Any]] = []
    for key, group_results in grouped.items():
        prices = [item.price for item in group_results]
        first = group_results[0]
        group_results.sort(key=lambda item: (item.price, -item.match_score, item.source_name))
        groups.append(
            {
                "variant_key": key,
                "product_family": first.product_family,
                "size_cm": first.size_cm,
                "weight_g": first.weight_g,
                "result_count": len(group_results),
                "lowest_price": min(prices) if prices else None,
                "average_price": average_decimal(prices),
                "median_price": median_decimal(prices),
                "results": group_results,
            }
        )

    groups.sort(
        key=lambda item: (
            item.get("product_family") or "",
            item.get("size_cm") if item.get("size_cm") is not None else Decimal("99999"),
            item.get("weight_g") if item.get("weight_g") is not None else Decimal("99999"),
        )
    )
    return groups


def format_variant_label(group: dict[str, Any]) -> str:
    parts: list[str] = []
    product_family = group.get("product_family")
    size_cm = group.get("size_cm")
    weight_g = group.get("weight_g")

    if product_family:
        parts.append(str(product_family))
    if size_cm is not None:
        parts.append(f"{size_cm.normalize()} cm")
    elif weight_g is not None:
        parts.append(f"{weight_g.normalize()} g")

    return " ".join(parts).strip() or str(group.get("variant_key") or "product")


def extract_next_data_results(source: CompetitorSource, search_url: str, query: str, html: str) -> list[CompetitorPriceMatch]:
    soup = BeautifulSoup(html, "html.parser")
    script = soup.find("script", id="__NEXT_DATA__")
    if script is None or not script.string:
        raise ValueError("Competitor search data not found")

    payload = json.loads(script.string)
    queries = payload.get("props", {}).get("pageProps", {}).get("dehydratedState", {}).get("queries", [])

    products: list[dict[str, Any]] = []
    availability_by_code: dict[str, str] = {}
    for entry in queries:
        query_key = entry.get("queryKey") or []
        state_data = entry.get("state", {}).get("data")
        if not query_key:
            continue

        if query_key[0] == "productSearch" and isinstance(state_data, dict):
            products = state_data.get("products") or []
        if query_key[0] == "availability" and isinstance(state_data, dict):
            product_code = state_data.get("productCode")
            if product_code:
                availability_by_code[str(product_code)] = "Toimitettavissa" if state_data.get("webstoreDeliverable") else "Ei tietoa"

    matches: list[CompetitorPriceMatch] = []
    for product in products:
        product_code = str(product.get("id", ""))
        match = build_match(
            source,
            search_url,
            query,
            product.get("name", ""),
            parse_price_decimal(product.get("price")),
            availability=availability_by_code.get(product_code),
        )
        if match is not None:
            matches.append(match)
    return matches


def extract_woocommerce_results(source: CompetitorSource, search_url: str, query: str, html: str) -> list[CompetitorPriceMatch]:
    soup = BeautifulSoup(html, "html.parser")
    matches: list[CompetitorPriceMatch] = []

    for product in soup.select("li.product"):
        title_node = product.select_one(".woocommerce-loop-product__title")
        link_node = product.select_one("a.woocommerce-LoopProduct-link[href]") or product.select_one("a[href]")
        if title_node is None or link_node is None:
            continue

        match = build_match(
            source,
            search_url,
            query,
            title_node.get_text(" ", strip=True),
            extract_text_price(product),
            product_url=urljoin(search_url, link_node.get("href", "")),
        )
        if match is not None:
            matches.append(match)

    return matches


def extract_shopify_results(source: CompetitorSource, search_url: str, query: str, html: str) -> list[CompetitorPriceMatch]:
    soup = BeautifulSoup(html, "html.parser")
    matches: list[CompetitorPriceMatch] = []
    seen_urls: set[str] = set()

    for link_node in soup.select('a[href*="/products/"]'):
        product_url = urljoin(search_url, link_node.get("href", ""))
        if not product_url or product_url in seen_urls:
            continue
        seen_urls.add(product_url)

        container = link_node
        for _ in range(4):
            if container.parent is None:
                break
            container = container.parent
            if getattr(container, "name", None) in {"li", "article", "div"}:
                break

        title = link_node.get_text(" ", strip=True)
        if not title:
            title_node = container.select_one(".card__heading, .product-item__title, .full-unstyled-link, .h5, h3, h2")
            title = title_node.get_text(" ", strip=True) if title_node else ""

        match = build_match(
            source,
            search_url,
            query,
            title,
            extract_text_price(container),
            product_url=product_url,
        )
        if match is not None:
            matches.append(match)

    return matches


def extract_shopify_suggest_json_results(
    source: CompetitorSource,
    search_url: str,
    query: str,
    payload: dict[str, Any],
) -> list[CompetitorPriceMatch]:
    product_entries = payload.get("resources", {}).get("results", {}).get("products", [])
    matches: list[CompetitorPriceMatch] = []
    search_origin = f"{urlparse(search_url).scheme}://{urlparse(search_url).netloc}"

    for product in product_entries:
        match = build_match(
            source,
            search_url,
            query,
            product.get("title", ""),
            parse_price_decimal(product.get("price")),
            product_url=urljoin(search_origin, product.get("url", "")),
            availability="Saatavilla" if product.get("available") else "Loppu",
        )
        if match is not None:
            matches.append(match)

    return matches


def extract_competitor_results(source: CompetitorSource, search_url: str, query: str, html: str) -> list[CompetitorPriceMatch]:
    if source.extractor == "next_data_search":
        return extract_next_data_results(source, search_url, query, html)
    if source.extractor == "woocommerce_search":
        return extract_woocommerce_results(source, search_url, query, html)
    if source.extractor == "shopify_search":
        return extract_shopify_results(source, search_url, query, html)
    raise ValueError(f"Unsupported extractor: {source.extractor}")


async def fetch_competitor_matches(
    client: httpx.AsyncClient,
    source: CompetitorSource,
    request: CompetitorPriceCheckRequest,
) -> list[CompetitorPriceMatch]:
    search_url = build_competitor_search_url(source.search_url_template, request.query)
    response = await client.get(search_url)
    response.raise_for_status()
    if source.extractor == "shopify_suggest_json":
        matches = extract_shopify_suggest_json_results(source, search_url, request.query, response.json())
    else:
        matches = extract_competitor_results(source, search_url, request.query, response.text)
    matches.sort(key=lambda item: (item.price, -item.match_score))
    return matches[: request.max_results_per_source]


def build_competitor_alerts(
    request: CompetitorPriceCheckRequest,
    variant_groups: list[dict[str, Any]],
) -> list[CompetitorPriceAlert]:
    if not variant_groups:
        return []

    alerts: list[CompetitorPriceAlert] = []
    threshold_multiplier = (Decimal("100") - request.massive_drop_threshold_pct) / Decimal("100")
    include_own_price_alerts = len(variant_groups) == 1

    for group in variant_groups:
        group_results = group.get("results") or []
        if not group_results:
            continue

        lowest = min(group_results, key=lambda item: item.price)
        median_price = group.get("median_price")
        variant_label = format_variant_label(group)

        if median_price is not None and len(group_results) >= 2 and lowest.price <= (median_price * threshold_multiplier).quantize(Decimal("0.01")):
            delta_pct = float(((median_price - lowest.price) / median_price) * Decimal("100"))
            alerts.append(
                CompetitorPriceAlert(
                    type="massive_drop_vs_median",
                    source_id=lowest.source_id,
                    source_name=lowest.source_name,
                    product_name=lowest.product_name,
                    variant_key=lowest.variant_key,
                    product_family=lowest.product_family,
                    size_cm=lowest.size_cm,
                    weight_g=lowest.weight_g,
                    product_url=lowest.product_url,
                    price=lowest.price,
                    reference_price=median_price,
                    delta_pct=round(delta_pct, 2),
                    message=(
                        f"{lowest.source_name} is {round(delta_pct, 2)}% below the competitor median for '{variant_label}'."
                    ),
                )
            )

        if include_own_price_alerts and request.own_price is not None and lowest.price <= (request.own_price * threshold_multiplier).quantize(Decimal("0.01")):
            delta_pct = float(((request.own_price - lowest.price) / request.own_price) * Decimal("100"))
            alerts.append(
                CompetitorPriceAlert(
                    type="massive_drop_vs_own_price",
                    source_id=lowest.source_id,
                    source_name=lowest.source_name,
                    product_name=lowest.product_name,
                    variant_key=lowest.variant_key,
                    product_family=lowest.product_family,
                    size_cm=lowest.size_cm,
                    weight_g=lowest.weight_g,
                    product_url=lowest.product_url,
                    price=lowest.price,
                    reference_price=request.own_price,
                    delta_pct=round(delta_pct, 2),
                    message=(
                        f"{lowest.source_name} is {round(delta_pct, 2)}% below your own price for '{variant_label}'."
                    ),
                )
            )

    return alerts


def parse_ollama_json(content: str) -> dict[str, str]:
    raw = content.strip()
    if raw.startswith("```"):
        raw = raw.strip("`")
        if raw.lower().startswith("json"):
            raw = raw[4:].strip()
    start = raw.find("{")
    end = raw.rfind("}")
    if start == -1 or end == -1:
        raise ValueError("Model response does not contain a JSON object")
    payload = json.loads(raw[start : end + 1])
    short_description = payload.get("short_description")
    description = payload.get("description")
    if not short_description or not description:
        raise ValueError("Model response is missing required fields")
    return {
        "short_description": short_description,
        "description": description,
    }


def parse_httpx_response_body(response: httpx.Response) -> Any:
    content_type = response.headers.get("content-type", "")
    if "application/json" in content_type.lower():
        try:
            return response.json()
        except json.JSONDecodeError:
            pass

    body = response.text.strip()
    if not body:
        return None

    try:
        return json.loads(body)
    except json.JSONDecodeError:
        return body


def parse_response_body(response: httpx.Response | requests.Response) -> Any:
    content_type = response.headers.get("content-type", "")
    if "application/json" in content_type.lower():
        try:
            return response.json()
        except json.JSONDecodeError:
            pass

    body = response.text.strip()
    if not body:
        return None

    try:
        return json.loads(body)
    except json.JSONDecodeError:
        return body


def build_woocommerce_api_url(base_url: str, rest_route: str) -> str:
    normalized_route = rest_route if rest_route.startswith("/") else f"/{rest_route}"
    return f"{base_url.rstrip('/')}/wp-json{normalized_route}"


def oauth_quote(value: str) -> str:
    return quote(str(value), safe="~")


def split_csv(value: str) -> list[str]:
    return [item.strip() for item in value.split(",") if item.strip()]


def normalize_optional_text(value: str | None) -> str | None:
    if value is None:
        return None
    trimmed = value.strip()
    return trimmed or None


def post_woocommerce_with_oauth(
    method: str,
    request_url: str,
    signing_url: str,
    consumer_key: str,
    consumer_secret: str,
    params: dict[str, Any] | None = None,
    payload: dict[str, Any] | None = None,
) -> requests.Response:
    auth = OAuth1(
        client_key=consumer_key,
        client_secret=consumer_secret,
        signature_method="HMAC-SHA256",
        signature_type="query",
    )
    prepared = requests.Request(method.upper(), signing_url, params=params, json=payload, auth=auth).prepare()
    signed_query = urlparse(prepared.url).query
    signed_url = request_url if not signed_query else f"{request_url}?{signed_query}"
    session = requests.Session()
    return session.request(method.upper(), signed_url, json=payload, timeout=60)


async def request_woocommerce(
    method: str,
    base_url: str,
    public_url: str,
    consumer_key: str,
    consumer_secret: str,
    rest_route: str,
    *,
    params: dict[str, Any] | None = None,
    payload: dict[str, Any] | None = None,
) -> httpx.Response | requests.Response:
    url = build_woocommerce_api_url(base_url, rest_route)
    signing_url = build_woocommerce_api_url(public_url, rest_route)
    parsed_base = urlparse(public_url)
    query_params = params or {}

    if parsed_base.scheme == "https":
        async with httpx.AsyncClient(timeout=60.0) as client:
            return await client.request(
                method.upper(),
                url,
                params={
                    **query_params,
                    "consumer_key": consumer_key,
                    "consumer_secret": consumer_secret,
                },
                json=payload,
            )

    return await asyncio.to_thread(
        post_woocommerce_with_oauth,
        method,
        url,
        signing_url,
        consumer_key,
        consumer_secret,
        query_params,
        payload,
    )


async def ensure_woocommerce_categories(
    category_names: list[str],
    credentials: ResolvedCredentials,
) -> list[dict[str, int]]:
    categories: list[dict[str, int]] = []
    seen_names: set[str] = set()

    for raw_name in category_names:
        category_name = raw_name.strip()
        if not category_name:
            continue

        category_key = category_name.casefold()
        if category_key in seen_names:
            continue
        seen_names.add(category_key)

        response = await request_woocommerce(
            "GET",
            credentials.base_url,
            credentials.public_url,
            credentials.consumer_key,
            credentials.consumer_secret,
            "/wc/v3/products/categories",
            params={"search": category_name, "per_page": 100},
        )
        parsed_response = parse_response_body(response)

        if response.status_code >= 400:
            raise HTTPException(
                status_code=response.status_code,
                detail={
                    "message": f"WooCommerce category lookup failed for '{category_name}'",
                    "woo_response": parsed_response,
                },
            )

        existing_categories = parsed_response if isinstance(parsed_response, list) else []
        matched_category = next(
            (
                category
                for category in existing_categories
                if isinstance(category, dict) and category.get("name", "").casefold() == category_key
            ),
            None,
        )

        if matched_category and matched_category.get("id"):
            categories.append({"id": int(matched_category["id"])})
            continue

        create_response = await request_woocommerce(
            "POST",
            credentials.base_url,
            credentials.public_url,
            credentials.consumer_key,
            credentials.consumer_secret,
            "/wc/v3/products/categories",
            payload={"name": category_name},
        )
        parsed_created = parse_response_body(create_response)

        if create_response.status_code >= 400:
            raise HTTPException(
                status_code=create_response.status_code,
                detail={
                    "message": f"WooCommerce category creation failed for '{category_name}'",
                    "woo_response": parsed_created,
                },
            )

        if not isinstance(parsed_created, dict) or not parsed_created.get("id"):
            raise HTTPException(
                status_code=502,
                detail={
                    "message": f"WooCommerce returned an invalid category response for '{category_name}'",
                    "woo_response": parsed_created,
                },
            )
        categories.append({"id": int(parsed_created["id"])})

    return categories


async def generate_copy(request: ProductCreateRequest) -> tuple[str, str, bool]:
    short_description, description, ai_generated, _ = await generate_copy_with_images(request)
    return short_description, description, ai_generated


async def generate_copy_with_images(
    request: ProductCreateRequest,
    image_payloads: list[ProductImagePayload] | None = None,
) -> tuple[str, str, bool, bool]:
    if not request.use_ai_copy:
        short_description, description = build_template_copy(request)
        return short_description, description, False, False

    encoded_images = [base64.b64encode(image.data).decode("utf-8") for image in image_payloads or []]

    async with httpx.AsyncClient(timeout=60.0) as client:
        response = await client.post(
            f"{settings.ollama_base_url.rstrip('/')}/api/generate",
            json={
                "model": settings.ollama_model,
                "prompt": build_prompt(request),
                "stream": False,
                "format": "json",
                "images": encoded_images or None,
            },
        )
        response.raise_for_status()
        response_payload = response.json()
        parsed = parse_ollama_json(response_payload.get("response", ""))
        return parsed["short_description"], parsed["description"], True, bool(encoded_images)


def resolve_credentials(request: ProductCreateRequest) -> ResolvedCredentials:
    base_url = str(request.credentials.base_url) if request.credentials and request.credentials.base_url else settings.woocommerce_base_url
    public_url = str(request.credentials.public_url) if request.credentials and request.credentials.public_url else settings.woocommerce_public_url
    consumer_key = request.credentials.consumer_key if request.credentials and request.credentials.consumer_key else settings.woocommerce_consumer_key
    consumer_secret = request.credentials.consumer_secret if request.credentials and request.credentials.consumer_secret else settings.woocommerce_consumer_secret
    media_username = request.credentials.media_username if request.credentials and request.credentials.media_username else settings.wordpress_media_username
    media_app_password = request.credentials.media_app_password if request.credentials and request.credentials.media_app_password else settings.wordpress_media_app_password

    if not consumer_key or not consumer_secret:
        raise HTTPException(
            status_code=400,
            detail="WooCommerce credentials are missing. Provide them in the request or environment.",
        )

    return ResolvedCredentials(
        base_url=base_url.rstrip("/"),
        public_url=public_url.rstrip("/"),
        consumer_key=consumer_key,
        consumer_secret=consumer_secret,
        media_username=media_username,
        media_app_password=media_app_password,
    )


def resolve_store_credentials() -> ResolvedCredentials:
    if not settings.woocommerce_consumer_key or not settings.woocommerce_consumer_secret:
        raise HTTPException(
            status_code=400,
            detail="WooCommerce credentials are missing in the environment. Product picker cannot query the store catalog.",
        )

    return ResolvedCredentials(
        base_url=settings.woocommerce_base_url.rstrip("/"),
        public_url=settings.woocommerce_public_url.rstrip("/"),
        consumer_key=settings.woocommerce_consumer_key,
        consumer_secret=settings.woocommerce_consumer_secret,
        media_username=settings.wordpress_media_username,
        media_app_password=settings.wordpress_media_app_password,
    )


async def list_store_products(search: str | None, page: int, per_page: int) -> tuple[list[StoreProductSummary], int | None, int | None]:
    credentials = resolve_store_credentials()
    params: dict[str, Any] = {
        "page": page,
        "per_page": per_page,
        "orderby": "date",
        "order": "desc",
        "status": "any",
    }
    if search:
        params["search"] = search

    response = await request_woocommerce(
        "GET",
        credentials.base_url,
        credentials.public_url,
        credentials.consumer_key,
        credentials.consumer_secret,
        "/wc/v3/products",
        params=params,
    )
    parsed_response = parse_response_body(response)

    if response.status_code >= 400:
        raise HTTPException(
            status_code=response.status_code,
            detail={
                "message": "WooCommerce product lookup failed",
                "woo_response": parsed_response,
            },
        )

    items = parsed_response if isinstance(parsed_response, list) else []
    summaries: list[StoreProductSummary] = []
    for item in items:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        summaries.append(
            StoreProductSummary(
                id=int(item["id"]),
                name=item.get("name", ""),
                sku=item.get("sku") or None,
                price=parse_price_decimal(item.get("price")),
                stock_quantity=item.get("stock_quantity"),
                status=item.get("status") or None,
                permalink=item.get("permalink") or None,
                categories=[category.get("name", "") for category in item.get("categories", []) if isinstance(category, dict) and category.get("name")],
            )
        )

    total = response.headers.get("X-WP-Total") if hasattr(response, "headers") else None
    total_pages = response.headers.get("X-WP-TotalPages") if hasattr(response, "headers") else None
    return summaries, int(total) if total else None, int(total_pages) if total_pages else None


async def upload_wordpress_media(
    credentials: ResolvedCredentials,
    image_payload: ProductImagePayload,
) -> dict[str, Any] | None:
    if not credentials.media_username or not credentials.media_app_password:
        return None

    media_url = f"{credentials.base_url}/wp-json/wp/v2/media"
    headers = {
        "Content-Disposition": f'attachment; filename="{image_payload.filename}"',
        "Content-Type": image_payload.content_type,
    }
    async with httpx.AsyncClient(timeout=60.0) as client:
        response = await client.post(
            media_url,
            content=image_payload.data,
            headers=headers,
            auth=(credentials.media_username, credentials.media_app_password),
        )

    parsed_response = parse_response_body(response)
    if response.status_code >= 400:
        raise HTTPException(
            status_code=response.status_code,
            detail={
                "message": "WordPress media upload failed",
                "woo_response": parsed_response,
            },
        )

    if not isinstance(parsed_response, dict):
        raise HTTPException(
            status_code=502,
            detail={
                "message": "WordPress returned an invalid media upload response",
                "woo_response": parsed_response,
            },
        )
    return parsed_response


async def create_woocommerce_product(
    request: ProductCreateRequest,
    short_description: str,
    description: str,
    image_payloads: list[ProductImagePayload] | None = None,
) -> dict[str, Any]:
    credentials = resolve_credentials(request)
    rest_route = "/wc/v3/products"
    categories = await ensure_woocommerce_categories(
        request.categories,
        credentials,
    )
    uploaded_media = None
    if image_payloads:
        uploaded_media = await upload_wordpress_media(credentials, image_payloads[0])

    payload: dict[str, Any] = {
        "name": request.product_name,
        "type": "simple",
        "regular_price": str(request.price),
        "description": request.description or description,
        "short_description": request.short_description or short_description,
        "manage_stock": True,
        "stock_quantity": request.inventory_qty,
        "in_stock": request.inventory_qty > 0,
        "status": request.status,
        "categories": categories,
        "tags": [{"name": tag} for tag in request.tags],
        "meta_data": [
            {"key": "product_used_for", "value": request.used_for},
            {"key": "product_how_to_use", "value": request.how_to_use},
        ],
    }
    if request.sku:
        payload["sku"] = request.sku
    if uploaded_media and uploaded_media.get("id"):
        payload["images"] = [{"id": int(uploaded_media["id"])}]

    response = await request_woocommerce(
        "POST",
        credentials.base_url,
        credentials.public_url,
        credentials.consumer_key,
        credentials.consumer_secret,
        rest_route,
        payload=payload,
    )

    if response.status_code >= 400:
        raise HTTPException(
            status_code=response.status_code,
            detail={
                "message": "WooCommerce product creation failed",
                "woo_response": parse_response_body(response),
            },
        )

    parsed_response = parse_response_body(response)
    if not isinstance(parsed_response, dict):
        raise HTTPException(
            status_code=502,
            detail={
                "message": "WooCommerce returned a non-JSON success response",
                "woo_response": parsed_response,
            },
        )
    return parsed_response


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/tools/check-competitor-prices", response_model=CompetitorPriceCheckResponse)
async def check_competitor_prices(request: CompetitorPriceCheckRequest) -> CompetitorPriceCheckResponse:
    configured_sources = load_competitor_sources()
    configured_by_id = {source.id: source for source in configured_sources}

    if request.competitor_source_ids:
        unknown_ids = [source_id for source_id in request.competitor_source_ids if source_id not in configured_by_id]
        if unknown_ids:
            raise HTTPException(status_code=400, detail=f"Unknown competitor source IDs: {', '.join(unknown_ids)}")
        selected_sources = [configured_by_id[source_id] for source_id in request.competitor_source_ids]
    else:
        selected_sources = configured_sources

    headers = {
        "User-Agent": "Mozilla/5.0 (compatible; OllamaProductTool/0.1; +http://localhost:8000)",
        "Accept-Language": "fi-FI,fi;q=0.9,en;q=0.8",
    }
    results: list[CompetitorPriceMatch] = []
    source_errors: dict[str, str] = {}

    async with httpx.AsyncClient(timeout=30.0, follow_redirects=True, headers=headers) as client:
        for source in selected_sources:
            try:
                results.extend(await fetch_competitor_matches(client, source, request))
            except Exception as exc:
                source_errors[source.id] = str(exc)

    results.sort(key=lambda item: (item.price, -item.match_score, item.source_name))
    prices = [item.price for item in results]
    lowest_price = min(prices) if prices else None
    average_price = average_decimal(prices)
    median_price = median_decimal(prices)
    variant_groups = build_variant_groups(results)
    alerts = build_competitor_alerts(request, variant_groups)

    return CompetitorPriceCheckResponse(
        query=request.query,
        own_price=request.own_price,
        source_count=len(selected_sources),
        result_count=len(results),
        lowest_price=lowest_price,
        average_price=average_price,
        median_price=median_price,
        massive_drop_detected=bool(alerts),
        results=results,
        variant_groups=variant_groups,
        alerts=alerts,
        source_errors=source_errors,
    )


@app.get("/tools/store-products", response_model=StoreProductSearchResponse)
async def store_products(search: str | None = None, page: int = 1, per_page: int = 20) -> StoreProductSearchResponse:
    bounded_per_page = max(1, min(per_page, 50))
    items, total, total_pages = await list_store_products(search, max(page, 1), bounded_per_page)
    return StoreProductSearchResponse(
        items=items,
        page=max(page, 1),
        per_page=bounded_per_page,
        total=total,
        total_pages=total_pages,
    )


@app.get("/", include_in_schema=False)
async def frontend() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.post("/tools/create-product", response_model=ProductCreateResponse)
async def create_product(request: ProductCreateRequest) -> ProductCreateResponse:
    pricing = resolve_product_request_pricing(request)
    fallback_used = False
    generation_error = None

    try:
        short_description, description, ai_generated, vision_used = await generate_copy_with_images(request)
    except (httpx.HTTPError, ValueError) as exc:
        if not request.fallback_to_template:
            raise HTTPException(status_code=502, detail=f"Ollama generation failed: {exc}") from exc
        short_description, description = build_template_copy(request)
        ai_generated = False
        vision_used = False
        fallback_used = True
        generation_error = str(exc)

    woo_response = await create_woocommerce_product(request, short_description, description)
    return ProductCreateResponse(
        product_id=woo_response["id"],
        product_permalink=woo_response.get("permalink"),
        status=woo_response["status"],
        ai_generated=ai_generated,
        fallback_used=fallback_used,
        vision_used=vision_used,
        generation_error=generation_error,
        short_description=request.short_description or short_description,
        description=request.description or description,
        product_image_url=(woo_response.get("images") or [{}])[0].get("src") if woo_response.get("images") else None,
        pricing=pricing.model_dump(mode="json") if pricing else None,
        woo_response=woo_response,
    )


@app.post("/tools/calculate-price", response_model=PriceCalculationResponse)
async def calculate_price(request: PriceCalculationRequest) -> PriceCalculationResponse:
    return calculate_price_details(
        request.purchase_price_vat0,
        request.margin_pct,
        request.vat_pct,
    )


@app.post("/tools/create-product-form", response_model=ProductCreateResponse)
async def create_product_form(
    product_name: str = Form(...),
    used_for: str = Form(...),
    how_to_use: str = Form(...),
    price: Decimal | None = Form(default=None),
    purchase_price_vat0: Decimal | None = Form(default=None),
    margin_pct: Decimal | None = Form(default=None),
    vat_pct: Decimal = Form(default=DEFAULT_VAT_PCT),
    inventory_qty: int = Form(...),
    sku: str | None = Form(default=None),
    status: str = Form(default="draft"),
    categories: str = Form(default=""),
    tags: str = Form(default=""),
    short_description: str | None = Form(default=None),
    description: str | None = Form(default=None),
    use_ai_copy: bool = Form(default=True),
    fallback_to_template: bool = Form(default=False),
    consumer_key: str | None = Form(default=None),
    consumer_secret: str | None = Form(default=None),
    media_username: str | None = Form(default=None),
    media_app_password: str | None = Form(default=None),
    image: UploadFile | None = File(default=None),
) -> ProductCreateResponse:
    credentials = None
    if any(normalize_optional_text(value) for value in [consumer_key, consumer_secret, media_username, media_app_password]):
        credentials = WooCredentials(
            consumer_key=normalize_optional_text(consumer_key),
            consumer_secret=normalize_optional_text(consumer_secret),
            media_username=normalize_optional_text(media_username),
            media_app_password=normalize_optional_text(media_app_password),
        )

    request = ProductCreateRequest(
        product_name=product_name,
        used_for=used_for,
        how_to_use=how_to_use,
        price=price,
        purchase_price_vat0=purchase_price_vat0,
        margin_pct=margin_pct,
        vat_pct=vat_pct,
        inventory_qty=inventory_qty,
        sku=normalize_optional_text(sku),
        categories=split_csv(categories),
        tags=split_csv(tags),
        short_description=normalize_optional_text(short_description),
        description=normalize_optional_text(description),
        status=status,
        use_ai_copy=use_ai_copy,
        fallback_to_template=fallback_to_template,
        credentials=credentials,
    )
    pricing = resolve_product_request_pricing(request)

    image_payloads: list[ProductImagePayload] = []
    if image and image.filename:
        image_bytes = await image.read()
        if image_bytes:
            image_payloads.append(
                ProductImagePayload(
                    filename=image.filename,
                    content_type=image.content_type or mimetypes.guess_type(image.filename)[0] or "application/octet-stream",
                    data=image_bytes,
                )
            )

    fallback_used = False
    generation_error = None

    try:
        short_generated, description_generated, ai_generated, vision_used = await generate_copy_with_images(request, image_payloads)
    except (httpx.HTTPError, ValueError) as exc:
        if not request.fallback_to_template:
            raise HTTPException(status_code=502, detail=f"Ollama generation failed: {exc}") from exc
        short_generated, description_generated = build_template_copy(request)
        ai_generated = False
        vision_used = False
        fallback_used = True
        generation_error = str(exc)

    woo_response = await create_woocommerce_product(
        request,
        short_generated,
        description_generated,
        image_payloads=image_payloads,
    )
    return ProductCreateResponse(
        product_id=woo_response["id"],
        product_permalink=woo_response.get("permalink"),
        status=woo_response["status"],
        ai_generated=ai_generated,
        fallback_used=fallback_used,
        vision_used=vision_used,
        generation_error=generation_error,
        short_description=request.short_description or short_generated,
        description=request.description or description_generated,
        product_image_url=(woo_response.get("images") or [{}])[0].get("src") if woo_response.get("images") else None,
        pricing=pricing.model_dump(mode="json") if pricing else None,
        woo_response=woo_response,
    )