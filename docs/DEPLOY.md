# Deploying PreCourier

## What you need

- A Linux server with Docker, a persistent disk, and a public domain pointing at it.
- One instance only. PreCourier uses SQLite, so it does not run on serverless
  hosting and must not be scaled to several copies.

## First start

```bash
cp .env.example .env
```

Fill in `DOMAIN` and `PRECOURIER_PEPPER`. Leave the integrations blank for now.

```bash
docker compose up -d --build
```

```bash
docker compose exec app python -m precourier.admin create-merchant shop1 "Shop name"
```

```bash
docker compose exec app python -m precourier.admin issue-key shop1 --mode live
```

The merchant starts in **shadow** mode: it records decisions and contacts nobody.
Open `https://<domain>/console`, enter the key, and set the real costs and margin
on the Policy page.

## Connect a store

- **Shopify:** add an "Order creation" webhook (JSON) to
  `https://<domain>/v1/stores/shopify/shop1`, and put its signing secret in
  `SHOPIFY_WEBHOOK_SECRET`.
- **WooCommerce:** add an "Order created" webhook to
  `https://<domain>/v1/stores/woocommerce/shop1` with a secret of your choosing,
  and set the same value in `WOOCOMMERCE_WEBHOOK_SECRET`.

Only cash-on-delivery orders are processed. PreCourier does not write back to the
store: register an outbound webhook (`POST /v1/webhooks`) and have your system
act on `order.released`, `order.cancelled` and `order.repaired`.

## Connect WhatsApp

1. In Meta Business, set up a Cloud API number and get a utility template
   approved. Its body takes one variable, the order reference. A payment template
   takes two: the reference and the link.
2. Set the `WHATSAPP_*` values. Point the app's webhook at
   `https://<domain>/v1/channels/whatsapp` and subscribe to `messages`.
3. Set the merchant's `default_channel` to `whatsapp` (`PATCH /v1/merchant/config`).

## Going live

Run shadow mode for at least two weeks and report outcomes (`POST /v1/outcomes`).
Then move to `advisory`, which messages buyers without holding parcels, and only
then to `gateway`. Set `holdout_rate_percent` to measure whether it helps.

## Backups

```bash
docker compose exec app python -m precourier.admin backup /data/backup-$(date +%F).db
```

Copy backups off the server; they contain buyer phone numbers and addresses, so
encrypt them. To restore, stop the app, replace `/data/precourier.db` with a
backup, delete any `-wal` and `-shm` files beside it, and start it again.

## Not covered

- No buyer-data deletion or retention job. India's DPDP rules need one; get
  legal advice before processing real buyers.
- No encryption at rest beyond what your disk provides, no SSO, no alerting.
- A slow WhatsApp or payment call delays other requests for up to 8 seconds.
  Suitable for a pilot, not for high volume.
- Shopify public-app distribution needs OAuth and privacy webhooks.
