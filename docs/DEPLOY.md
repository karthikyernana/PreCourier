# Deploying PreCourier

## What you need

- A Linux server with Docker, a persistent disk, and a domain pointing at it.
- One instance only. PreCourier uses SQLite, so it does not run on serverless
  hosting and must not be scaled to several copies.
- An SMTP account, if people should sign up themselves or get email.

## First start

```bash
cp .env.example .env
```

Fill in `DOMAIN`, `PRECOURIER_PEPPER` and `PRECOURIER_ENCRYPTION_KEY`. Everything
else can wait. The server refuses to start with unsafe settings and says why.

```bash
docker compose up -d --build
```

Create the first account. It asks for a password.

```bash
docker compose exec app python -m precourier.admin create-user you@example.com "Shop name"
```

Sign in at `https://<domain>/login`. A new store starts in **shadow** mode: it
records decisions and contacts nobody.

## Set up a store

1. **Decision rules:** enter the real margin and shipping costs. The starting
   values are examples.
2. **Connections:** connect the store, a message channel, and courier tracking.
   Each entry shows the webhook address to paste into that service. Credentials
   are encrypted, and the page never shows them again.
3. Run in shadow mode for at least two weeks. Then try `advisory`, which messages
   buyers without holding parcels, and only then `gateway`.
4. Set a control group percentage, to measure whether it helps.

WhatsApp needs a utility template approved by Meta with one variable, the order
reference. SMS needs a DLT-registered MSG91 template using `##ref##` and
`##link##`. A payment template takes the reference and the link.

## What runs by itself

Every minute the server releases expired holds, sends webhooks and store updates,
and checks for problems. Every day it makes an encrypted backup in `/data/backups`
(the last 14 stay), checks the database and every audit chain, erases buyers past
their store's retention period, and retrains risk models that have drifted or have
a fifth more to learn from.

Problems go to `PRECOURIER_ALERT_EMAIL` and `PRECOURIER_ALERT_WEBHOOK`, once each,
and again after six hours if they stay. Also watch `/health` from outside: a server
that is down cannot send its own alert.

## Backups

Copy `/data/backups` to another machine; a backup on the same disk does not survive
that disk. To make one by hand:

```bash
docker compose exec app python -m precourier.admin backup /data/backups/manual.sealed
```

To restore, decrypt into a new file:

```bash
docker compose exec app python -m precourier.admin restore /data/backups/manual.sealed /data/restored.db
```

Then stop the app, move `/data/precourier.db` and any `-wal` and `-shm` files beside
it out of the way, rename the restored file to `precourier.db`, and start the app.

## If something goes wrong

| Alert | What to do |
|---|---|
| released without a decision | Parcels shipped, but unchecked. Read `docker compose logs app`. |
| could not be delivered | Open "API and webhooks" for the error, fix it, then "Try again". |
| past their release time | The timer has stopped. Restart the app. |
| provider failing | WhatsApp, SMS or email is down. Orders are released meanwhile. |
| integrity | Stop the app and restore the last good backup. |

## Before real buyers

- Get `/privacy` and `/terms` reviewed by a lawyer. They say "Draft" until you set
  `PRECOURIER_LEGAL_REVIEWED=1`.
- Have native speakers check the buyer page. Only English was written with review.
- Test each connection with one real order. None has run against a live service.
