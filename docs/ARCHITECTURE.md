# EventFlow Architecture

EventFlow is a paid and free event ticketing platform built with Django, DRF, PostgreSQL, Redis, Celery, and Stripe.

Most of the app is standard web/API code, so this document focuses on the parts where money, ticket counts, and background jobs have to stay in sync.

---

## 1. High-Level Building Blocks

| Component | Role |
|---|---|
| **Django + DRF** | Web pages, REST API (`/api/`), OpenAPI docs (`/api/swagger-ui/`), and Stripe webhook endpoint |
| **PostgreSQL** | Primary database; provides row-level locks (`SELECT ... FOR UPDATE`) for safe ticket inventory |
| **Redis** | Cache store, user session backend (for fast cart reads), and Celery broker/result backend |
| **Celery Workers & Beat** | Background tasks (checkout fulfillment, QR codes, PDFs, emails, refunds, analytics) and scheduled jobs |
| **Stripe** | Hosted checkout sessions, product/price sync, webhook events, and refunds |

---

## 2. How Paid Checkout Works

Paid ticketing has two classic failure modes:
1. **Overselling:** Two buyers try to buy the last seat at the same time.
2. **Double-issuing:** A user double-clicks checkout, or Stripe sends the same webhook twice.

### Step 1: Creating the Checkout Session (`payments/api/views.py`)

When a buyer clicks pay (`POST /api/payments/ticket-checkout-session/`):
- Duplicate ticket lines in the cart are merged into one entry per ticket type.
- The server checks current stock, rejects free tickets (which use the free flow), and forwards an `Idempotency-Key` to Stripe (using the client header, or a per-user/per-cart 1-minute bucket as a fallback).
- If Stripe returns the same session for a retried request, EventFlow checks `Transaction.objects.filter(session_id=session_id).exists()` and skips creating duplicate `PENDING` rows.

### Step 2: Fast Webhook Receipt (`stripe_webhook`)

When payment finishes, Stripe sends `checkout.session.completed` to `/api/payments/webhook/stripe/`:
- EventFlow verifies the Stripe signature (`stripe.Webhook.construct_event`). Invalid signatures return `400` and queue nothing.
- Unpaid/async sessions (`payment_status` other than `"paid"` or `None`) are acknowledged with `200` without issuing tickets.
- Otherwise, the webhook saves the `payment_intent` ID on the `PENDING` transactions, queues `process_checkout_session.delay(session_id)` in Celery, and returns `200` immediately so Stripe does not time out and retry.

### Step 3: Locking Inventory & Issuing Tickets (`payments/tasks.py`)

The Celery worker runs `process_checkout_session` inside `transaction.atomic()`:

```python
with transaction.atomic():
    # 1. Lock only PENDING transactions so duplicate webhooks queue and exit cleanly
    transactions = list(
        Transaction.objects.select_for_update()
        .filter(session_id=session_id, payment_status="PENDING")
        .order_by("ticket_type_id", "id")
    )
    if not transactions:
        return {"status": "already_processed", "session_id": session_id}

    # 2. Lock ticket types in sorted ID order so concurrent orders cannot deadlock
    ticket_type_ids = sorted({txn.ticket_type_id for txn in transactions})
    locked_tickets = {
        ticket.id: ticket
        for ticket in TicketType.objects.select_for_update()
        .filter(id__in=ticket_type_ids)
        .order_by("id")
    }

    # 3. Validate every item before changing any row
    for txn in transactions:
        if locked_tickets[txn.ticket_type_id].quantity_available < txn.quantity:
            raise InsufficientStockError(...)

    # 4. Decrement stock, create RSVP, mark Transaction SUCCESS
    ...
```

Key safety rules in this task:
- **No deadlocks:** Locking `TicketType` rows in ascending `id` order ensures two concurrent multi-ticket checkouts never wait on each other in opposite orders.
- **No partial orders:** Stock is checked across all items before any quantity is decremented.
- **No wasted retries on sold-out orders:** The task uses `acks_late=True` and retries transient errors up to 3 times with backoff, but sets `dont_autoretry_for=(InsufficientStockError,)` and marks oversold `PENDING` rows as `FAILURE`.
- **No orphan jobs on rollback:** QR generation and ticket email tasks are scheduled inside `transaction.on_commit(...)`, so they only run if the database commit succeeds.

```text
Stripe Checkout ──webhook──▶ process_checkout_session (Celery, idempotent)
                               ├─ mark Transaction SUCCESS
                               ├─ decrement TicketType & create RSVP
                               └─ on_commit:
                                    ├─ generate_qr_code (1:1 with Transaction)
                                    └─ send ticket email
```

---

## 3. How Free RSVPs Work

Free events and zero-price tickets bypass Stripe (`payments/services.py` and `FreeCheckoutApiView`):
- `create_free_rsvp()` runs inside `transaction.atomic()` and locks the `TicketType` row with `select_for_update()`.
- If an event has no ticket tiers yet, `get_or_create_free_ticket()` creates a system-generated `Free RSVP` ticket.
- It checks for an existing non-cancelled `RSVP` for the same `(event, user, ticket_type)` so double-clicks return the existing ticket instead of creating duplicates.
- It decrements `quantity_available`, creates a `0.00` `Transaction` + `RSVP`, and creates the `QRCode` **synchronously** so attendees can view their ticket right away even if no Celery worker is running.

---

## 4. Tickets, Check-In & Refunds

- **QR codes (`qr_codes/`):** Each `QRCode` has a `OneToOneField` to `Transaction` (`on_delete=models.PROTECT`) and encodes `{SITE_URL}/ticket/{rsvp.id}/` using `segno`.
- **PDF tickets (`events/tasks.py`):** `generate_ticket_pdf` renders `events/ticket_pdf.html` via WeasyPrint in the background so heavy PDF generation does not block web requests.
- **Door check-in (`events/api/views.py`):** The event organizer updates attendance via `update_rsvp_status` (`mark_attended`, `mark_unattended`, `cancel`, `remove`), and `RSVP.save()` keeps `is_active` and `is_completed` consistent.
- **Refunds (`payments/tasks.py`):** `refund_transaction` checks that the transaction is `SUCCESS`, calls `stripe.Refund.create(payment_intent=...)`, marks the transaction `REFUNDED`, and cancels/deactivates the linked `RSVP`.

---

## 5. Background Queues & Scheduled Jobs

Tasks are split across three Celery queues (`rsvp/settings.py`) so slow jobs never delay user-facing ones like emails:

| Queue | What Runs Here |
|---|---|
| `default` | Checkout processing, refunds, analytics updates, general tasks |
| `emails` | Ticket confirmation emails, reminders, notifications |
| `heavy` | Heavy batch jobs (`*.heavy_*` tasks); PDF rendering and Stripe product sync also run in Celery workers |

Workers run with `acks_late=True`, `reject_on_worker_lost=True`, a 240s soft limit, and a 300s hard limit.

Additional automation:
- **Stripe product sync (`events/signals.py`):** Saving a new or repriced paid `TicketType` triggers `create_stripe_product_for_ticket` after commit to create the Stripe Product and Price.
- **Periodic jobs (`rsvp/celery.py`):** Celery Beat schedules hourly `mark_finished_events` (marks ended events finished, which auto-creates an `EventPaymentBill` via signal) plus daily event reminders, analytics summaries/refreshes, and currency rate updates.

---

## 6. Performance: Caching, Analytics & Indexes

- **Redis cache & sessions:** Django sessions use `django_redis` (`SESSION_ENGINE = "django.contrib.sessions.backends.cache"`) for fast cart updates. `events/signals.py` invalidates `event:<id>`, `events:home`, and `events:list` whenever an event changes, and `rsvp/cache_utils.py` provides `cache.add()` lock helpers to prevent cache stampedes.
- **Pre-computed analytics (`analytics/`):** `EventAnalytics` and `TicketTypeAnalytics` store totals updated by Celery tasks via `RSVP` `post_save` signals (`transaction.on_commit`), so organizer dashboards read summary rows instead of scanning all RSVPs.
- **3-query dashboard charts (`events/views.py`):** The 12-month revenue, attendee, and event trend uses three `TruncMonth` queries joined in Python rather than one query per month.
- **Composite database indexes (`events/models.py`, `payments/models.py`):** `RSVP` has five composite indexes (`event + created_at`, `attendee + created_at`, `transaction_id`, `is_active + is_cancelled + is_attended`, and `event + is_active`) alongside indexes on `Transaction` (`session_id`, `transaction_id`, `user + created_at`, `payment_status + created_at`, `ticket_type + payment_status`) to match dashboard and check-in filters.

---

## 7. Auth, Permissions & Rate Limiting

- **Custom user & roles (`user_profiles/`):** `CustomUser` uses email as the login identifier and tracks attendee/organizer role state.
- **API authentication (`rsvp/settings.py`):** Supports Session, Basic, and JWT (`SimpleJWT`) auth with `IsAuthenticated` as the default DRF permission.
- **Ownership scoping:** Buyers can only list or view their own `Transaction` records, organizers can only modify their own events/ticket types/RSVPs, and RSVPs are only visible to the attendee or event organizer.
- **Rate limits (`rsvp/throttles.py`):** Redis-backed DRF throttles cap `login` (10/min), `signup` (10/min), `payment` (20/min), `anon` (100/hr), and `user` (1000/hr).

---

## 8. Test Coverage

`pytest.ini` points at `rsvp.settings_test`, which uses a real PostgreSQL database (because SQLite does not support `SELECT ... FOR UPDATE` concurrency tests), fast MD5 password hashing, in-memory email, and eager Celery. Point it at any Postgres instance with `POSTGRES_TEST_DB`, `POSTGRES_TEST_USER`, `POSTGRES_TEST_PASSWORD`, `POSTGRES_TEST_HOST`, and `POSTGRES_TEST_PORT`.

Currently covered:
- **Concurrency & idempotency (`payments/tests.py`):** Sequential and concurrent duplicate webhook delivery (one RSVP, one stock decrement), oversold orders rolling back to `FAILURE`, invalid Stripe signatures rejected, retried checkout reusing one Stripe session and one `PENDING` row, and free RSVP/checkout flows.
- **Authorization & scoping (`events/tests.py`, `payments/tests.py`):** Transaction list/detail scoped to the requesting user, anonymous writes rejected, non-owners blocked with `403`, and RSVP visibility restricted to attendee/organizer.
- **Dashboard & auth (`events/tests.py`, `user_profiles/tests/`):** 12-month dashboard series staying at three queries, ticket preview without QR code not crashing, and user registration/login.

Stub test modules still to fill out: `analytics/tests.py`, `qr_codes/tests.py`, `communication/tests.py`, `registration/tests.py`, and `support/tests.py`.
