from celery import shared_task
from django.db import transaction

from events.models import RSVP, TicketType
from .models import Transaction


class InsufficientStockError(Exception):
    """Paid inventory is gone; retrying cannot fix it."""


def _enqueue_ticket_side_effects(payload):
    """Fan out QR generation and email delivery after the DB commit."""
    from qr_codes.tasks import generate_qr_code
    from communication.tasks.mail_tasks import ticket_payment_user_mail

    for item in payload:
        generate_qr_code.delay(item["transaction_id"])
        ticket_payment_user_mail.delay(
            user_name=item["user_name"],
            recipients=[item["email"]],
        )


def _process_session(session_id):
    with transaction.atomic():
        # Claim the PENDING rows first. The row lock makes the check-then-act
        # below safe against duplicate Stripe deliveries.
        transactions = list(
            Transaction.objects.select_for_update()
            .select_related("ticket_type__event", "user")
            .filter(session_id=session_id, payment_status="PENDING")
            .order_by("ticket_type_id", "id")
        )
        if not transactions:
            return {"status": "already_processed", "session_id": session_id}

        # Lock every affected ticket type in a deterministic order so two
        # concurrent checkouts cannot deadlock each other.
        ticket_type_ids = sorted({txn.ticket_type_id for txn in transactions})
        locked_tickets = {
            ticket.id: ticket
            for ticket in TicketType.objects.select_for_update()
            .filter(id__in=ticket_type_ids)
            .order_by("id")
        }

        # Validate the whole order before mutating anything.
        for txn in transactions:
            ticket = locked_tickets[txn.ticket_type_id]
            if ticket.quantity_available < txn.quantity:
                raise InsufficientStockError(
                    f"Not enough tickets available for {ticket.name}. "
                    f"Available: {ticket.quantity_available}, "
                    f"Requested: {txn.quantity}"
                )

        side_effects = []
        for txn in transactions:
            ticket = locked_tickets[txn.ticket_type_id]
            ticket.quantity_available -= txn.quantity
            ticket.save(update_fields=["quantity_available"])

            rsvp = RSVP.objects.create(
                event=ticket.event,
                attendee=txn.user,
                transaction_id=txn.transaction_id,
                ticket_qty=txn.quantity,
                total_charge=txn.amount * txn.quantity,
                is_active=True,
                metadata={},
            )

            txn.payment_status = "SUCCESS"
            txn.rsvp = rsvp
            txn.save(update_fields=["payment_status", "rsvp"])

            side_effects.append(
                {
                    "transaction_id": str(txn.id),
                    "user_name": txn.user.first_name
                    or txn.user.email.split("@")[0],
                    "email": txn.user.email,
                }
            )

        # Never call .delay() inside the atomic block: a rollback would leave
        # orphaned QR/email jobs behind.
        transaction.on_commit(
            lambda payload=side_effects: _enqueue_ticket_side_effects(payload)
        )

        return {
            "status": "success",
            "session_id": session_id,
            "processed": len(transactions),
        }


@shared_task(
    bind=True,
    autoretry_for=(Exception,),
    dont_autoretry_for=(InsufficientStockError,),
    retry_backoff=True,
    max_retries=3,
    acks_late=True,
    reject_on_worker_lost=True,
)
def process_checkout_session(self, session_id: str):
    """
    Turn a completed Stripe checkout session into RSVPs exactly once.

    - ``select_for_update`` on the PENDING transactions serialises duplicate
      webhook deliveries.
    - Ticket types are locked in id order to avoid deadlocks.
    - Stock is validated for every line before any row is mutated.
    - QR/email jobs are queued only after the transaction commits.
    - Insufficient stock is non-retryable and marks the transaction FAILURE.
    """
    try:
        return _process_session(session_id)
    except InsufficientStockError:
        Transaction.objects.filter(
            session_id=session_id, payment_status="PENDING"
        ).update(payment_status="FAILURE")
        raise


@shared_task
def refund_transaction(transaction_id: str):
    """
    Process refund for a transaction via Stripe API.
    Called when organizer requests refund or automatic refund triggers.
    """
    import stripe
    from decouple import config

    stripe.api_key = config("STRIPE_SECRET_KEY")

    try:
        with transaction.atomic():
            txn = Transaction.objects.select_related("rsvp").get(id=transaction_id)

            if txn.payment_status != "SUCCESS":
                return {"status": "failed", "reason": "Transaction not successful"}

            if txn.transaction_id:
                stripe.Refund.create(payment_intent=txn.transaction_id)

            txn.payment_status = "REFUNDED"
            txn.save(update_fields=["payment_status"])

            if txn.rsvp:
                txn.rsvp.is_cancelled = True
                txn.rsvp.is_active = False
                txn.rsvp.save(update_fields=["is_cancelled", "is_active"])

            return {"status": "success", "transaction_id": transaction_id}

    except Exception as e:
        return {"status": "failed", "error": str(e)}
