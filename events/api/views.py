from django.contrib.auth.decorators import login_required
from django.db.models import Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.views.decorators.http import require_http_methods
from drf_spectacular.utils import extend_schema
from rest_framework import filters, generics, status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.exceptions import PermissionDenied
from rest_framework.permissions import (
    SAFE_METHODS,
    AllowAny,
    BasePermission,
    IsAuthenticated,
)
from rest_framework.pagination import PageNumberPagination
from rest_framework.response import Response

from user_profiles.models import Organizer

from ..models import RSVP, Event, EventImage, TicketType
from .serializers import (EventDetailSerializer, EventSerializer,
                          RSVPSerializer, TicketTypeSerializer)


class IsOrganizerOrReadOnly(BasePermission):
    """Public reads; only the event's organizer may write."""

    def has_object_permission(self, request, view, obj):
        if request.method in SAFE_METHODS:
            return True
        organizer = getattr(obj, "organizer", None)
        if organizer is None and hasattr(obj, "event"):
            organizer = obj.event.organizer
        return bool(organizer and organizer.user_id == request.user.id)


class IsRSVPOwnerOrOrganizer(BasePermission):
    """Attendees read their own RSVP; organizers manage RSVPs for their events."""

    def has_object_permission(self, request, view, obj):
        if obj.attendee_id == request.user.id:
            return request.method in SAFE_METHODS
        return obj.event.organizer.user_id == request.user.id


class StandardResultsSetPagination(PageNumberPagination):
    page_size = 5
    page_size_query_param = 'page_size'



class EventListCreateView(generics.ListCreateAPIView):
    queryset = Event.objects.filter(is_published=True, is_active=True).select_related('organizer').prefetch_related('images', 'tickettype_set').order_by("created_at")
    serializer_class = EventSerializer
    filter_backends = [filters.SearchFilter]
    search_fields = ['name', 'location', 'date']

    def get_permissions(self):
        if self.request.method == "POST":
            return [IsAuthenticated()]
        return [AllowAny()]

    def perform_create(self, serializer):
        organizer = Organizer.objects.filter(
            user=self.request.user, is_active=True
        ).first()
        if organizer is None:
            raise PermissionDenied("Create an organizer profile first.")
        serializer.save(organizer=organizer)


class EventDetailView(generics.RetrieveUpdateDestroyAPIView):
    queryset = Event.objects.select_related('organizer').prefetch_related('images', 'tickettype_set', 'attendees')
    serializer_class = EventDetailSerializer
    permission_classes = [IsOrganizerOrReadOnly]


class TicketTypeListCreateView(generics.ListCreateAPIView):
    queryset = TicketType.objects.select_related('event').order_by("created_at")
    serializer_class = TicketTypeSerializer

    def get_permissions(self):
        if self.request.method == "POST":
            return [IsAuthenticated()]
        return [AllowAny()]

    def get_queryset(self):
        queryset = super().get_queryset()
        event_id = self.request.query_params.get("event")
        if event_id:
            return queryset.filter(event_id=event_id)
        if self.request.user.is_authenticated:
            return queryset.filter(event__organizer__user=self.request.user)
        return queryset.none()

    def perform_create(self, serializer):
        event = serializer.validated_data["event"]
        if event.organizer.user_id != self.request.user.id:
            raise PermissionDenied("You can only add tickets to your own events.")
        serializer.save()


class TicketTypeDetailView(generics.RetrieveUpdateDestroyAPIView):
    queryset = TicketType.objects.select_related('event')
    serializer_class = TicketTypeSerializer
    permission_classes = [IsOrganizerOrReadOnly]


@extend_schema(
    summary="List all the users of each event.",
    description="Return a list of all user details of each event.",
)
class RSVPListCreateView(generics.ListCreateAPIView):
    queryset = RSVP.objects.all()
    serializer_class = RSVPSerializer
    filter_backends = [filters.SearchFilter]
    pagination_class = StandardResultsSetPagination
    search_fields = ['attendee__username', 'attendee__email']
    permission_classes = [IsAuthenticated]

    def perform_create(self, serializer):
        serializer.save(attendee=self.request.user)

    def get_queryset(self):
        queryset = super().get_queryset()
        event_id = self.request.query_params.get("event")
        status = self.request.query_params.get("status")
        ticket = self.request.query_params.get("ticket")

        if event_id:
            # Organizer view: return all RSVPs for the event
            queryset = queryset.filter(event_id=event_id)
            # Security: only the event's organizer may view attendees
            if not queryset.filter(event__organizer__user=self.request.user).exists():
                return RSVP.objects.none()
        else:
            # Attendee view: only the user's own RSVPs
            queryset = queryset.filter(attendee=self.request.user)

        # 🧩 Filter by status
        if status == "attended":
            queryset = queryset.filter(is_attended=True)
        elif status == "registered":
            queryset = queryset.filter(is_cancelled=False)
        elif status == "cancelled":
            queryset = queryset.filter(is_cancelled=True)

        if ticket:
            queryset = queryset.filter(transaction__ticket_type__id=ticket)
        return queryset.order_by("created_at")
    
    def list(self, request, *args, **kwargs):
        queryset = self.get_queryset()
        page = self.paginate_queryset(queryset)
        serializer = self.get_serializer(page, many=True)

        # 🧮 Calculate stats (always against non-cancelled RSVPs)
        base = queryset.filter(is_cancelled=False)
        total_registered = base.count()
        attended_count = base.filter(is_attended=True).count()
        pending_count = base.filter(is_attended=False).count()
        attendance_rate = (
            round((attended_count / total_registered) * 100, 2)
            if total_registered > 0
            else 0
        )

        stats = {
            "total_registered": total_registered,
            "attended_count": attended_count,
            "pending_count": pending_count,
            "attendance_rate": attendance_rate,
        }

        # ✅ Combine paginated results + stats
        paginated_response = self.get_paginated_response(serializer.data)
        paginated_response.data["stats"] = stats
        return paginated_response


class RSVPDetailView(generics.RetrieveUpdateDestroyAPIView):
    serializer_class = RSVPSerializer
    permission_classes = [IsAuthenticated, IsRSVPOwnerOrOrganizer]

    def get_queryset(self):
        user = self.request.user
        return RSVP.objects.filter(
            Q(attendee=user) | Q(event__organizer__user=user)
        )


@api_view(['PATCH'])
@permission_classes([IsAuthenticated])
def update_rsvp_status(request, rsvp_id):
    """
    PATCH API to update RSVP status
    """
    try:
        rsvp = get_object_or_404(RSVP, id=rsvp_id)
        
        # Check if user is the organizer of the event
        if request.user != rsvp.event.organizer.user:
            return Response(
                {"error": "You don't have permission to update this RSVP."},
                status=status.HTTP_403_FORBIDDEN
            )
        
        action = request.data.get('action')
        
        if action == 'mark_attended':
            rsvp.is_attended = True
            rsvp.is_completed = True
            rsvp.is_active = False
        elif action == 'mark_unattended':
            rsvp.is_attended = False
            rsvp.is_completed = False
            rsvp.is_active = True
        elif action == 'cancel':
            rsvp.is_cancelled = True
            rsvp.is_active = False
            rsvp.is_completed = False
        elif action == 'remove':
            # Completely remove the RSVP
            rsvp.delete()
            return Response(
                {"message": "RSVP removed successfully."},
                status=status.HTTP_200_OK
            )
        else:
            return Response(
                {"error": "Invalid action."},
                status=status.HTTP_400_BAD_REQUEST
            )
        
        # Save changes if not removing
        if action != 'remove':
            rsvp.save()
            
        serializer = RSVPSerializer(rsvp)
        return Response({
            "message": f"RSVP updated successfully.",
            "rsvp": serializer.data
        }, status=status.HTTP_200_OK)
        
    except RSVP.DoesNotExist:
        return Response(
            {"error": "RSVP not found."},
            status=status.HTTP_404_NOT_FOUND
        )
    except Exception as e:
        return Response(
            {"error": str(e)},
            status=status.HTTP_500_INTERNAL_SERVER_ERROR
        )
    

@login_required
@require_http_methods(["DELETE"])
def delete_event_image(request, event_id, image_id):
    event = get_object_or_404(Event, id=event_id, organizer__user=request.user)
    image = get_object_or_404(EventImage, id=image_id, event=event)
    image.image.delete(save=False)  # delete file from storage
    image.delete()
    return JsonResponse({"success": True, "message": "Event image deleted successfully"})


@login_required
@require_http_methods(["DELETE"])
def delete_ticket_image(request, event_id, ticket_id):
    event = get_object_or_404(Event, id=event_id, organizer__user=request.user)
    ticket_img = get_object_or_404(TicketType, id=ticket_id, event=event)
    ticket_img.image = None
    ticket_img.save(update_fields=["image"])
    return JsonResponse({"success": True, "message": "Ticket image deleted successfully"})


class OrganizerEventsView(generics.ListAPIView):
    """API endpoint for organizer to search their own events (including drafts)"""
    serializer_class = EventSerializer
    permission_classes = [IsAuthenticated]
    
    def get_queryset(self):
        user = self.request.user
        # Only return events for the current organizer
        events = Event.objects.filter(organizer__user=user).order_by('-created_at')
        
        # Filter by status
        status_filter = self.request.query_params.get('status', 'all')
        today = timezone.now()
        
        if status_filter == 'active':
            events = events.filter(
                date__date=today.date(),
                is_active=True,
                is_published=True
            )
        elif status_filter == 'upcoming':
            events = events.filter(date__gt=today, is_active=True, is_published=True)
        elif status_filter == 'past':
            events = events.filter(date__lt=today, is_active=True, is_published=True)
        elif status_filter == 'draft':
            events = events.filter(is_published=False)
        
        # Search functionality
        search = self.request.query_params.get('search', '')
        if search:
            events = events.filter(
                Q(name__icontains=search) |
                Q(description__icontains=search) |
                Q(location__icontains=search)
            )
        
        return events.select_related('organizer').prefetch_related('images', 'tickettype_set')

