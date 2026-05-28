# product.md

## Product overview

`ollama_product_tool` is a personal ecommerce assistant for a WooCommerce store owner.

It combines three jobs in one local tool:

- create products faster with AI-assisted copy
- calculate pricing from margin and VAT inputs
- monitor competitors and surface actionable pricing signals

## Primary user

The primary user is the store owner or operator, not an end customer.

This means the product should optimize for:

- speed of daily merchandising work
- clarity of pricing decisions
- signal over noise in competitor monitoring
- confidence when publishing or adjusting products

## Core workflows

### 1. Product creation

The operator fills one form with:

- product name
- purpose and usage
- either direct price or purchase price plus margin
- inventory
- categories and tags
- optional image

The system can then:

- calculate the final selling price
- generate short and long WooCommerce copy with Gemma
- upload the image to WordPress media
- create the draft product in WooCommerce

### 2. Competitor desk

The operator checks one product or a short watchlist of priority products.

The system should:

- find relevant competitor matches
- separate variants by parsed size and weight
- avoid mixing accessories and bundles with the target product
- show the cheapest relevant offer
- flag cases where a competitor is materially below the store's own price

### 3. Daily owner monitoring

The longer-term goal is an owner dashboard that answers:

- what changed today
- which products need action first
- where margins are under pressure
- where competitors launched a discount or new offer

## Product principles

- Be operator-first: optimize for merchant workflows, not generic consumer search.
- Be explicit: show why a price or alert was produced.
- Be variant-aware: do not mix `5 cm` with `7 cm`.
- Be conservative with alerts: avoid false positives that waste time.
- Be local-first: assume this runs inside a controlled store-owner environment.

## Current scope

- local FastAPI service
- local static frontend
- WooCommerce integration
- Ollama Gemma integration
- competitor checks for configured known sources

## Near-term roadmap

- saved named watchlists
- scheduled scans and daily summaries
- competitor history over time
- stronger catalog picker and store-side filters
- product-level action recommendations for repricing and merchandising