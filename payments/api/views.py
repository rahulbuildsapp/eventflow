import stripe
from decouple import config
from django.conf import settings
from django.contrib.auth import get_user_model
from django.http import JsonResponse
from django.shortcuts import HttpResponse, redirect
from django.urls import reverse
from django.views.decorators.csrf import csrf_exempt
from rest_framework import filters, generics, permissions, status
from rest_framework.response import Response
from rest_framework.views import APIView

from events.models import Event, TicketType

from ..models import Transaction, TransactionOfOrganizer
from .serializers import (
    TransactionOfOrganizerSerializer,
    TransactionSerializer)

stripe.api_key = config("STRIPE_SECRET_KEY")


# class EventPaymentBillListView(generics.ListAPIView):
#     queryset = EventPaymentBill.objects.all()
#     serializer_class = EventPaymentBillSerializer


# class EventPaymentBillDetailView(generics.RetrieveAPIView):
#     queryset = EventPaymentBill.objects.all()
#     serializer_class = EventPaymentBillSerializer



class EventsCheckoutAPIView(APIView):

    def get(self, request, *args, **kwargs):
        cart_items = request.session.get("cart", [])  # stored as [{id, quantity}, ...]
        if not cart_items:
            return Response({"error": "Cart is empty"}, status=status.HTTP_400_BAD_REQUEST)
        event = None
        tickets_data = []
        total_cost = 0

        for item in cart_items:
            try:
                ticket = TicketType.objects.get(id=item["id"])
                if not event:
                    event = ticket.event
                qty = int(item.get("quantity", 1))
                subtotal = ticket.price * qty

                tickets_data.append({
                    "id": ticket.id,
                    "name": ticket.name,
                    "price": ticket.price,
                    "quantity": qty,
                    "subtotal": subtotal,
                })

                total_cost += subtotal
            except TicketType.DoesNotExist:
                continue

        if not event:
            return Response({"error": "Invalid cart data"}, status=status.HTTP_400_BAD_REQUEST)

        return Response({
            "event": {
                "id": event.id,
                "name": event.name,
                "date": event.date,
                "location": event.location,
            },
            "tickets": tickets_data,
            "total_cost": total_cost
        }, status=status.HTTP_200_OK)


class FreeCheckoutApiView(APIView):
    """Confirm zero-price carts without going through Stripe."""

    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, *args, **kwargs):
        from ..services import create_free_rsvp

        tickets_data = request.data.get("tickets") or []
        if not isinstance(tickets_data, list) or not tickets_data:
            return Response(
                {"error": "Your cart is empty."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        results = []
        try:
            for item in tickets_data:
                ticket_id = item.get("ticket_id") or item.get("id")
                quantity = int(item.get("quantity") or 1)
                ticket = TicketType.objects.select_related("event").get(id=ticket_id)

                if ticket.price != 0:
                    return Response(
                        {"error": "This cart requires payment."},
                        status=status.HTTP_400_BAD_REQUEST,
                    )

                rsvp, created = create_free_rsvp(
                    request.user,
                    ticket.event,
                    ticket_type=ticket,
                    quantity=quantity,
                )
                results.append(
                    {
                        "rsvp_id": rsvp.id,
                        "ticket_id": ticket.id,
                        "created": created,
                    }
                )
        except TicketType.DoesNotExist:
            return Response(
                {"error": "One of the selected tickets no longer exists."},
                status=status.HTTP_404_NOT_FOUND,
            )
        except ValueError as exc:
            return Response(
                {"error": str(exc)},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if len(results) == 1:
            redirect_url = reverse("preview-ticket", args=[results[0]["rsvp_id"]])
        else:
            redirect_url = reverse("my-rsvp-history")

        return Response(
            {"success": True, "results": results, "redirect_url": redirect_url},
            status=status.HTTP_200_OK,
        )


class TransactionListCreateView(generics.ListCreateAPIView):
    serializer_class = TransactionSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        # A buyer may only ever see their own transactions.
        return Transaction.objects.filter(user=self.request.user).select_related(
            "ticket_type__event", "rsvp"
        )

    def perform_create(self, serializer):
        serializer.save(user=self.request.user)


class TransactionDetailView(generics.RetrieveAPIView):
    serializer_class = TransactionSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        return Transaction.objects.filter(user=self.request.user).select_related(
            "ticket_type__event", "rsvp"
        )


class TransactionOfOrganizerListCreateView(generics.ListCreateAPIView):
    serializer_class = TransactionOfOrganizerSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        return TransactionOfOrganizer.objects.filter(
            event_bill__organizer__user=self.request.user
        ).select_related("event_bill__organizer")


class TransactionOfOrganizerDetailView(generics.RetrieveAPIView):
    serializer_class = TransactionOfOrganizerSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        return TransactionOfOrganizer.objects.filter(
            event_bill__organizer__user=self.request.user
        ).select_related("event_bill__organizer")


class TicketCheckoutApiView(APIView):
    """
    To buy multiple tickets:

    [
        { "ticket_id": 4, "quantity": 2 },
        { "ticket_id": 7, "quantity": 1 },
        { "ticket_id": 8, "quantity": 3 }
    ]
    """
    from rsvp.throttles import PaymentRateThrottle
    throttle_classes = [PaymentRateThrottle]

    serializer_class = None

    def post(self, request, *args, **kwargs):
        tickets_data = request.data.get("tickets")
        if not isinstance(tickets_data, list) or not tickets_data:
            return Response(
                {"error": "Request must be a non-empty list of tickets."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Merge duplicate lines so one ticket type maps to one transaction row.
        merged = {}
        try:
            for item in tickets_data:
                ticket_id = int(item.get("ticket_id"))
                quantity = int(item.get("quantity") or 0)
                if quantity < 1:
                    raise ValueError
                merged[ticket_id] = merged.get(ticket_id, 0) + quantity
        except (TypeError, ValueError):
            return Response(
                {"error": "Each ticket must have a ticket_id and a positive quantity."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        line_items = []
        transactions_to_create = []

        for ticket_id, quantity in merged.items():
            try:
                ticket_obj = TicketType.objects.get(id=ticket_id)
            except TicketType.DoesNotExist:
                return Response(
                    {"error": f"Ticket with id {ticket_id} not found."},
                    status=status.HTTP_404_NOT_FOUND,
                )

            if ticket_obj.quantity_available < quantity:
                return Response(
                    {"error": f"Not enough tickets available for {ticket_obj.name}. Only {ticket_obj.quantity_available} left."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            if ticket_obj.price == 0:
                return Response(
                    {"error": "This order contains a free ticket. Please confirm it without payment."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            if not ticket_obj.stripe_price_id:
                return Response(
                    {"error": f"Stripe price ID missing for ticket {ticket_id}."},
                    status=status.HTTP_500_INTERNAL_SERVER_ERROR,
                )

            line_items.append(
                {"price": ticket_obj.stripe_price_id, "quantity": quantity}
            )
            transactions_to_create.append(
                Transaction(
                    user=request.user,
                    ticket_type=ticket_obj,
                    currency="INR",
                    amount=ticket_obj.price,
                    quantity=quantity,
                    payment_status="PENDING",
                )
            )

        idempotency_key = request.headers.get(
            "Idempotency-Key"
        ) or self._cart_idempotency_key(request, merged)

        try:
            checkout_session = stripe.checkout.Session.create(
                line_items=line_items,
                payment_method_types=["card"],
                mode="payment",
                success_url=settings.SITE_URL
                + "/checkout/success?session_id={CHECKOUT_SESSION_ID}",
                cancel_url=settings.SITE_URL + "/checkout/cancel",
                client_reference_id=str(request.user.id),
                metadata={"user_id": request.user.id},
                idempotency_key=idempotency_key,
            )
        except stripe.error.StripeError:
            return Response(
                {"error": "Something went wrong in payment session"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

        session_id = checkout_session["id"]
        # A retried request returns the same Stripe session; do not duplicate
        # the PENDING rows or the webhook would create two RSVPs.
        if not Transaction.objects.filter(session_id=session_id).exists():
            for txn in transactions_to_create:
                txn.session_id = session_id
            Transaction.objects.bulk_create(transactions_to_create)

        return Response({"checkout_url": checkout_session["url"]})

    @staticmethod
    def _cart_idempotency_key(request, merged):
        """Stable fallback key for clients that do not send Idempotency-Key.

        Bucketing by minute dedupes a double-click while still allowing the
        same cart to be purchased again later.
        """
        import hashlib

        from django.utils import timezone

        bucket = int(timezone.now().timestamp() // 60)
        cart = ",".join(f"{tid}:{qty}" for tid, qty in sorted(merged.items()))
        raw = f"{request.user.id}|{cart}|{bucket}"
        return "checkout-" + hashlib.sha256(raw.encode()).hexdigest()[:32]


@csrf_exempt
def stripe_webhook(request):
    """
    Stripe webhook handler - now delegates to Celery task for async processing.

    Instead of processing everything synchronously (which blocks and can timeout),
    we queue the task and return immediately. This ensures:
    - Fast webhook response (< 50ms vs ~2s)
    - Stripe doesn't retry due to timeout
    - Background processing handles QR, RSVP, email
    """
    from ..tasks import process_checkout_session

    payload = request.body
    sig_header = request.META.get("HTTP_STRIPE_SIGNATURE")
    event = None

    try:
        event = stripe.Webhook.construct_event(
            payload, sig_header, settings.STRIPE_WEBHOOK_SECRET_KEY
        )
    except ValueError:
        return HttpResponse(status=400)
    except stripe.error.SignatureVerificationError:
        return HttpResponse(status=400)

    if event["type"] == "checkout.session.completed":
        session = event["data"]["object"]
        session_id = session.get("id")
        payment_intent = session.get("payment_intent")

        # Async payment methods complete before the money has settled; let
        # Stripe send checkout.session.async_payment_succeeded instead.
        if session.get("payment_status") not in (None, "paid"):
            return HttpResponse(status=200)

        user_id = session.get("client_reference_id") or session["metadata"].get("user_id")

        if not user_id:
            return HttpResponse(status=400)

        try:
            get_user_model().objects.get(id=user_id)
        except Exception:
            return HttpResponse(status=400)

        # Update transaction with payment_intent from Stripe
        if payment_intent:
            Transaction.objects.filter(session_id=session_id).update(
                transaction_id=payment_intent
            )

        process_checkout_session.delay(session_id)

    return HttpResponse(status=200)


def transaction_qr(request):
    """
    API endpoint to get QR code URL for a transaction by session_id.
    """
    from qr_codes.models import QRCode

    session_id = request.GET.get("session_id")
    if not session_id:
        return JsonResponse({"error": "session_id required"}, status=400)

    transaction = Transaction.objects.filter(session_id=session_id).first()
    if not transaction:
        return JsonResponse({"error": "transaction not found"}, status=404)

    qr = QRCode.objects.filter(transaction=transaction).first()
    if qr and qr.code_image:
        return JsonResponse({"qr_url": qr.code_image.url})
    return JsonResponse({"qr_url": None})
