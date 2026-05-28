# AGENTS.md

## Scope

This file applies to the `ollama_product_tool` service.

## Project purpose

This service is a local ecommerce assistant for WooCommerce. It currently supports:

- price calculation from purchase price, margin, and VAT
- AI-assisted product creation with Ollama Gemma
- image-aware product copy generation
- competitor price checks with variant-aware grouping
- a browser frontend for product creation and competitor monitoring

## Stack

- FastAPI backend in `app/main.py`
- static frontend in `app/static/index.html`
- Docker service name: `ollama-product-tool`
- local WordPress and WooCommerce stack managed from the workspace root `docker-compose.yml`

## Working rules for this repo

- Keep changes minimal and local to the requested feature.
- Prefer extending existing endpoints and UI flows over introducing parallel patterns.
- Preserve the current UX direction: one local operator-facing tool, not a public storefront.
- When changing competitor logic, avoid broad fuzzy matching that mixes different product variants.
- When changing product creation, keep WooCommerce behavior deterministic and explicit.

## Common commands

Run from the workspace root:

```bash
docker compose up -d --build
```

Rebuild only this service:

```bash
docker compose build ollama-product-tool && docker compose up -d ollama-product-tool
```

Run Ollama so the container can reach it:

```bash
OLLAMA_HOST=0.0.0.0:11434 ollama serve
```

## Important implementation notes

- WooCommerce local HTTP access uses OAuth signing, so keep `WOOCOMMERCE_BASE_URL` and `WOOCOMMERCE_PUBLIC_URL` distinct.
- Media upload uses WordPress application password auth, not WooCommerce API keys.
- The competitor desk is intended for high-value watchlists, not full-catalog crawling.
- Size-aware competitor checks should keep variants separated by parsed measurements such as `5 cm`, `7 cm`, and `7,5 cm`.

## Preferred next extensions

- saved watchlists
- scheduled monitoring jobs
- richer filtering for accessories, bundles, and category mismatches
- competitor history and trend tracking