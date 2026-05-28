# Ollama Gemma WooCommerce Product Tool

This service exposes a FastAPI endpoint that accepts product details, asks an Ollama-hosted Gemma model to draft WooCommerce-ready copy, and creates the product through the WooCommerce REST API.

## Endpoints

- `GET /`
- `GET /health`
- `POST /tools/calculate-price`
- `POST /tools/create-product`
- `POST /tools/create-product-form`
- `POST /tools/check-competitor-prices`
- `GET /tools/store-products`

The browser frontend is available at `http://localhost:8000/`.

Swagger UI is available at `http://localhost:8000/docs` through the frontend proxy, or directly at `http://localhost:8001/docs`.

## Quick start

### Prerequisites

- Docker and Docker Compose

### What is already included

- WordPress itself now comes directly from the official `wordpress:php8.3-apache` image.
- WordPress site files live in the Docker volume `wordpress_data`, not in Git.
- Because of that, you do not need to commit WordPress core files to GitHub.
- WooCommerce is not required in the repository either; install and activate it in WordPress admin during first setup.

### Start the stack

From the workspace root, run:

```bash
docker compose up -d --build
```

Then check startup progress:

```bash
docker compose ps
docker compose logs -f ollama ollama-init
```

On the first run, startup can take a while because the `ollama-init` service pulls the configured model into the Docker volume. During that time, `docker compose up` may appear to stall even though the stack is working normally.

### First-use checklist

1. Open `http://localhost:8080` and complete the normal WordPress setup if the site is not initialized yet.
2. Log in to WordPress admin at `http://localhost:8080/wp-admin`.
3. Install and activate WooCommerce if it is not already installed.
4. Complete the WooCommerce onboarding enough for REST API access to work.
5. Create WooCommerce REST API keys.
6. Create a WordPress application password for media uploads if you want frontend image uploads to attach to products.
7. Copy `.env.example` to `.env` in the workspace root and fill in the real values.
8. Open the demo UI at `http://localhost:8000`.

### Default local URLs

- Frontend: `http://localhost:8000`
- FastAPI backend: `http://localhost:8001`
- WordPress: `http://localhost:8080`
- phpMyAdmin: `http://localhost:8081`
- Ollama API: `http://localhost:11434`

### Troubleshooting

- If `ollama-init` keeps waiting for a long time, check `docker compose logs -f ollama ollama-init`. The first model pull is usually the slowest step.
- If the frontend opens but product creation fails, verify `WOOCOMMERCE_CONSUMER_KEY`, `WOOCOMMERCE_CONSUMER_SECRET`, `WORDPRESS_MEDIA_USERNAME`, and `WORDPRESS_MEDIA_APP_PASSWORD` in the root `.env`.
- If WordPress serves an install screen or WooCommerce is missing, finish the normal WordPress and WooCommerce setup in the browser first.

## GitHub-friendly repo layout

This project is set up so you can keep the repository small:

- Do not commit `.env`.
- Do not commit `.venv/`.
- Do not commit local WordPress files or database dumps.
- Let Docker volumes hold WordPress and Ollama runtime data.

If you still have an old local `wordpress/` folder from the earlier setup, you can keep it on your machine, but it should stay ignored by Git.

## Required environment variables

Add these to the root `.env` file used by Docker Compose:

```env
OLLAMA_BASE_URL=http://ollama:11434
OLLAMA_MODEL=gemma4:e4b
WOOCOMMERCE_BASE_URL=http://wordpress
WOOCOMMERCE_PUBLIC_URL=http://localhost:8080
WOOCOMMERCE_CONSUMER_KEY=ck_xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx
WOOCOMMERCE_CONSUMER_SECRET=cs_xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx
WORDPRESS_MEDIA_USERNAME=admin
WORDPRESS_MEDIA_APP_PASSWORD=xxxx xxxx xxxx xxxx xxxx xxxx
```

Use `WOOCOMMERCE_BASE_URL` for the internal Docker network URL the FastAPI container can reach and `WOOCOMMERCE_PUBLIC_URL` for the public store URL WooCommerce uses when validating OAuth signatures.
Use `WORDPRESS_MEDIA_USERNAME` and `WORDPRESS_MEDIA_APP_PASSWORD` if you want uploaded frontend images to be sent to the WordPress media library and attached to the product.

## Rebuild the stack

If you changed the FastAPI service, frontend, or Docker wiring and want to rebuild and restart the whole local stack, run this from the workspace root:

```bash
docker compose up -d --build
```

If you only want to rebuild and restart the FastAPI service, use:

```bash
docker compose build ollama-product-tool && docker compose up -d ollama-product-tool
```

## Ollama in Docker

The Docker Compose stack now starts Ollama in its own container and pulls the configured model through the `ollama-init` service.

If you want to change the model, set `OLLAMA_MODEL` in the root `.env` before running Compose.

You can inspect the local Ollama service with:

```bash
docker compose logs -f ollama ollama-init
```

## Example request

```bash
curl -X POST http://localhost:8000/tools/create-product \
  -H 'Content-Type: application/json' \
  -d '{
    "product_name": "Magnetic Cable Organizer",
    "used_for": "keeping charging cables tidy on a desk or bedside table",
    "how_to_use": "Place the organizer on a flat surface, clip each cable into a slot, and route the cable ends where you need them.",
    "price": 19.90,
    "inventory_qty": 45,
    "categories": ["Desk Accessories"],
    "tags": ["cable management", "home office"],
    "status": "draft"
  }'
```

You can also let the service calculate the selling price from a VAT 0 purchase price and margin percentage. The service applies VAT (default `25.5%`) and rounds the final consumer price to the nearest `0.05`.

```bash
curl -X POST http://localhost:8000/tools/calculate-price \
  -H 'Content-Type: application/json' \
  -d '{
    "purchase_price_vat0": 8.25,
    "margin_pct": 25,
    "vat_pct": 25.5
  }'
```

Example product creation with calculated pricing:

```bash
curl -X POST http://localhost:8000/tools/create-product \
  -H 'Content-Type: application/json' \
  -d '{
    "product_name": "Magnetic Cable Organizer",
    "used_for": "keeping charging cables tidy on a desk or bedside table",
    "how_to_use": "Place the organizer on a flat surface, clip each cable into a slot, and route the cable ends where you need them.",
    "purchase_price_vat0": 8.25,
    "margin_pct": 25,
    "vat_pct": 25.5,
    "inventory_qty": 45,
    "categories": ["Desk Accessories"],
    "tags": ["cable management", "home office"],
    "status": "draft"
  }'
```

## Image upload flow

- The browser frontend now accepts a product image file.
- When an image is provided, Gemma can use it as visual context for the generated copy.
- If WordPress media credentials are configured, the same image is uploaded to the media library and attached to the created product.
- The JSON endpoint `POST /tools/create-product` remains available for non-file clients.

## Competitor price check

- `POST /tools/check-competitor-prices` queries configured competitor search pages and extracts matching product prices.
- `GET /tools/store-products` searches your own WooCommerce catalog so the frontend can build quick checks and watchlists from live store products.
- The initial source list includes three configured competitor sources.
- One configured source uses Shopify suggest JSON rather than browser automation, so the service stays lighter than a Playwright-based scraper.
- The endpoint returns normalized prices, source errors, parsed variant data, and `variant_groups` so products like `5 cm`, `7 cm`, and `7,5 cm` are separated instead of compared as one mixed result set.
- Each result now includes `product_family`, `size_cm`, `weight_g`, and `variant_key` when those can be parsed from the product title.
- Massive-drop alerts are now evaluated per `variant_group`, not against the whole mixed query. This avoids false alerts when multiple sizes or bundles are present in one search.
- Own-price alerts are only emitted when the search resolves to a single variant group. If the query spans multiple sizes, the comparison is treated as ambiguous and no own-price alert is generated.
- The browser frontend now includes a `Competitor desk` tab with a quick-check form, a priority watchlist, and a store-product picker that can load products straight from WooCommerce.
- Size-specific queries now filter out mismatched measurements and obvious accessory or bundle titles such as backpacks, sling packs, and assortment packs when those terms are not part of the query.

Example request:

```bash
curl -X POST http://localhost:8000/tools/check-competitor-prices \
  -H 'Content-Type: application/json' \
  -d '{
    "query": "Rapala Countdown",
    "own_price": 14.90,
    "massive_drop_threshold_pct": 20
  }'
```

## Notes

- If `short_description` or `description` is omitted, the service asks Gemma to generate them.
- Product creation now accepts either a direct `price` or the combination `purchase_price_vat0` + `margin_pct`. If the calculator fields are present, the rounded calculated price is used for WooCommerce.
- If Ollama is unavailable and `fallback_to_template` is enabled, the service still creates the product using a deterministic template.
- The frontend leaves fallback disabled by default so Gemma failures are visible instead of silently producing template copy.
- Category names are resolved to existing WooCommerce categories and created automatically if they do not exist yet.
- Product image upload from the frontend requires WordPress media credentials because WooCommerce REST keys alone do not upload files to the media library.
- Per-request WooCommerce credentials can be provided inside the `credentials` object if you do not want to use environment variables.
- The demo stack now uses three app containers: WordPress, Ollama, and the separate frontend proxy. The FastAPI backend stays on its own internal service and is also exposed on port `8001` for direct debugging.