# ChatClose: AI WhatsApp Sales Assistant (multi-client)

One app that runs AI sales assistants on WhatsApp for many businesses (car dealers, real estate, fashion, restaurants).
Each client gets their own WhatsApp number, catalog, FAQs, payment account (Paystack) and a private dashboard link.

## What it does
- Answers customers 24/7 on WhatsApp using ONLY the client's catalog, FAQs and business info
- Captures leads (name, interest, budget, timeline, hot/warm/cold) and alerts the owner on WhatsApp for hot leads
- Takes orders: prices and totals are computed by the server (the AI cannot invent prices), then sends a Paystack link
- Money goes straight to the client: each client uses their own Paystack secret key
- Marks orders paid from the Paystack webhook and notifies customer and owner
- Books viewings, inspections, test drives and fittings
- Sends photos from the catalog
- Hands off to a human (negotiation, complaints, unknowns) and pauses the bot for that chat
- Follow-up nudges for quiet leads (scheduler hits `/cron/followups`)
- Owner can control it from WhatsApp: `STATS`, `PAUSE <phone>`, `RESUME <phone>`, `REPLY <phone> <message>`
- Dashboard (you) and portal link (client): chats, leads (CSV export), orders, bookings, catalog (CSV import), FAQs, settings
- Safety: webhook signature checks (Meta and Paystack), duplicate-message protection, per-customer rate limit, never asks for card/PIN

## Run it locally
```
pip install -r requirements.txt
cp .env.example .env     # fill it in, then: export $(grep -v '^#' .env | xargs)
python app.py            # http://localhost:8000  (log in at /login with ADMIN_PASSWORD)
python -m pytest tests   # 9 tests: order flow, payment webhook, handoff, owner commands, dashboard access
```
Without `WA_TOKEN`/client tokens the app runs in dry-run mode (logs messages instead of sending). Without `ANTHROPIC_API_KEY` it sends a safe fallback reply.

## Deploy (pick one)
**Render / Railway (easiest):** new Web Service from this folder. Start command is in `Procfile`.
Add a persistent disk mounted at `/data` and set `DB_PATH=/data/chatclose.db`. Set all variables from `.env.example`
(`BASE_URL` = your public https URL). **Keep 1 instance** (SQLite).
**VPS (Hetzner, DigitalOcean):** `docker build -t chatclose . && docker run -d -p 8000:8000 -v chatclose:/data --env-file .env chatclose`, then put Caddy or Nginx in front for HTTPS.
**Scheduler:** a free cron service (cron-job.org) calls `https://YOUR_URL/cron/followups?key=CRON_KEY` every 30 minutes.

## Connect WhatsApp (Meta Cloud API), once
1. developers.facebook.com > Create App > Business > add the **WhatsApp** product.
2. WhatsApp > Configuration: Callback URL `https://YOUR_URL/webhook`, Verify token = your `VERIFY_TOKEN`. Subscribe to **messages**.
3. App settings > Basic: copy **App Secret** into `META_APP_SECRET`.
4. For each client: add and verify their phone number in WhatsApp Manager (complete Business Verification with their CAC documents). Copy the **Phone Number ID**.
5. Create a **System User** token (permanent) with `whatsapp_business_messaging` and `whatsapp_business_management`. Paste it as the client's token in the dashboard (or put one shared token in `WA_TOKEN`).
6. Use a number that is NOT already on the regular WhatsApp app (or delete it from there first).

## Onboard a client (about 1 hour of work)
1. `/admin` > Add a client: name, niche, owner WhatsApp, Phone Number ID, token. Tick "sample data" to start from a template.
2. Open their dashboard > **Catalog**: upload their items (CSV or by hand, with photo links). **FAQs**: add 10 real questions. **Settings**: address, hours, delivery zones (`Lekki Phase 1=1500`), deposit %, Paystack secret key or bank details.
3. Restaurant/fashion: in the client's Paystack dashboard, set the webhook URL to `https://YOUR_URL/paystack/<client id>` (shown in Settings).
4. Test from your own phone: 10 normal chats, then try tricky ones (haggling, angry customer, wrong item, voice note). Fix FAQs and catalog, not code.
5. Send the client their portal link (`/c/<token>`) and put their WhatsApp number in their Instagram bio.
6. Read their chats daily for the first week.

## Important notes
- WhatsApp allows free-form replies only within 24h of the customer's last message. For owner alerts outside that window, ask the owner to message the bot number once a day (or create an approved alert template and set it up in `tools.alert_owner`). All alerts are always visible on the dashboard Overview.
- Meta charges per conversation/message type; verify current pricing and set client fees accordingly.
- Customers' phone numbers and chats are personal data: include data terms in your client agreement (Nigeria Data Protection Act 2023) and keep your server and dashboard passwords private.
- SQLite is fine for dozens of clients. When you grow, move to Postgres and a task queue.

## Files
`app.py` web + webhooks + dashboard | `bot.py` message pipeline, owner commands, follow-ups | `ai.py` Claude + prompt |
`tools.py` actions the AI can request (lead, photos, order, booking, handoff) | `niches.py` per-niche scripts and sample data |
`whatsapp.py` Meta API | `paystack.py` payments | `db.py` storage | `templates/` dashboard | `tests/`

## Client 1: 3001 Autos (Abuja)
`python seed_3001autos.py` creates the client with its prompt (sales plus sourcing, logistics, armoring handling), settings and FAQs.
Finish in /admin: Phone Number ID + token, owner WhatsApp, real address/hours (FAQs marked CONFIRM), then upload the catalog
using `clients/3001_autos/catalog_template.csv` (columns: name, price, category, description, image_url, in_stock).
Services (sourcing, import/export, armoring) never get quoted by the bot: it collects details, saves a lead and hands off to the team.
