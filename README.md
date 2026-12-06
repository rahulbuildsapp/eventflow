# EventFlow

Paid event ticketing for organizers — where the money and the inventory have to agree.

Publish an event, define ticket types, process payments via Stripe, issue QR-coded tickets, scan attendees in at the door, and track live sales metrics. Built around the two hardest problems in ticketing: **preventing overselling under concurrent load** and **handling duplicate or out-of-order payment webhooks**.

[Django 5](https://www.djangoproject.com/) · [DRF](https://www.django-rest-framework.org/) · [PostgreSQL](https://www.postgresql.org/) · [Redis](https://redis.io/) · [Celery](https://docs.celeryq.dev/) · [Stripe](https://stripe.com/) · Bootstrap 5

## Engineering Highlights

* **Concurrency-safe inventory:** Locks `TicketType` rows with PostgreSQL `SELECT ... FOR UPDATE` in deterministic ID order during checkout fulfillment, validating all line items before decrementing inventory or creating RSVPs.
* **Idempotent checkout & webhooks:** Forwards an `Idempotency-Key` to Stripe Checkout (with a per-user/cart fallback) and claims `PENDING` transactions under `select_for_update()` in Celery so replayed `checkout.session.completed` webhooks exit safely without double-issuing tickets.
* **1:1 QR ticket binding:** Binds each generated `QRCode` (`segno`) `OneToOne` to a confirmed `Transaction` encoding the ticket check-in URL, alongside WeasyPrint PDF ticket rendering.
* **Async queues & denormalized analytics:** Separates checkout/refunds (`default`), ticket emails (`emails`), and heavy rendering (`heavy`) across Celery queues backed by Redis, while keeping `EventAnalytics` and `TicketTypeAnalytics` counters updated off the request path.

See [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) for the full locking model, webhook state machine, and queue layout.

## Checkout & Webhook Flow

```mermaid
flowchart LR
    A["Buyer Checkout"] -->|"POST /api/payments/ticket-checkout-session/ + Idempotency-Key"| B["Stripe Checkout Session"]
    B -->|"checkout.session.completed"| C["Stripe Webhook: Verify Signature & Enqueue"]
    C --> D["Celery: process_checkout_session"]
    D --> E{"DB Transaction (select_for_update)"}
    E -->|"Already processed"| F["Exit Idempotently"]
    E -->|"Insufficient stock"| G["Rollback & Mark FAILURE"]
    E -->|"Stock available"| H["Decrement TicketType, Create RSVP, Mark SUCCESS"]
    H -->|"transaction.on_commit"| I["Generate 1:1 QR Code & Send Ticket Email"]
```

<!-- Optional: add dashboard or ticket screenshots here -->
<!-- ![Organizer Dashboard](docs/images/dashboard.png) -->

## Quick Start

### Local (no Docker)

Requires Python 3.12+. Uses SQLite, an in-process cache, database-backed sessions, console email, and eager Celery — no PostgreSQL, Redis, or SMTP server needed for day-to-day development.

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements/requirements.txt

cp .env.example .env
export DJANGO_SETTINGS_MODULE=rsvp.settings_local

python manage.py migrate
python manage.py seed_demo        # demo event + attendee
python manage.py seed_events      # sample events across categories
python manage.py createsuperuser
python manage.py runserver
```

Open [http://localhost:8000/](http://localhost:8000/) (admin at [http://localhost:8000/admin/](http://localhost:8000/admin/)).

> **Frontend assets:** Compiled CSS (`static/css/app.css`) is committed. If you edit `assets/scss/`, rebuild with `npm install && npm run build:css` (Node 18+).

### Docker (full stack)

Runs Django, PostgreSQL, Redis, Celery worker, Celery beat, Flower, and Redis Commander.

```bash
cp .env.example .env
# Set DB_ENGINE=postgres and your Stripe test keys in .env
docker compose up --build
docker compose exec web python manage.py migrate
docker compose exec web python manage.py createsuperuser
```

## Running Tests

The test suite requires PostgreSQL to exercise row-level locking in concurrency tests (`pytest.ini` uses `rsvp.settings_test`). Point it at any PostgreSQL instance (for example on port `5432` or the Docker `db` service) via environment variables, then run:

```bash
export POSTGRES_TEST_DB=eventflow
export POSTGRES_TEST_USER=postgres
export POSTGRES_TEST_PASSWORD=postgres
export POSTGRES_TEST_HOST=localhost
export POSTGRES_TEST_PORT=5432

python -m pytest -q
```

## Project Layout

```text
events/          events, ticket types, organizer dashboard, RSVP lifecycle, PDF tickets
payments/        cart, Stripe checkout, transactions, webhook processing, refunds
qr_codes/        QR generation and storage, bound 1:1 to a transaction
analytics/       denormalized per-event and per-ticket counters, refresh tasks
communication/   email delivery, sessions, cleanup tasks
registration/    attendee signup
user_profiles/   organizer and attendee profiles, role handling
support/         contact and helpdesk
rsvp/            Django settings, Celery app, cache utilities, throttles
docs/            architecture and design notes
```

## License

All rights reserved.
