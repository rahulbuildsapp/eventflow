import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone
from events.models import Event, TicketType, RSVP
from user_profiles.models import Organizer, Role

User = get_user_model()


@pytest.fixture
def attendee_user(db):
    role, _ = Role.objects.get_or_create(name='attendee')
    user = User.objects.create_user(
        username='attendee_user',
        email='attendee@example.com',
        password='testpassword',
        current_role=role
    )
    user.available_roles.add(role)
    return user


@pytest.fixture
def organizer_user(db):
    role, _ = Role.objects.get_or_create(name='organizer')
    user = User.objects.create_user(
        username='organizer_user',
        email='organizer@example.com',
        password='testpassword',
        current_role=role
    )
    user.available_roles.add(role)
    Organizer.objects.create(
        user=user,
        organizer_name='Test Organizer',
        organizer_email='testorg@example.com',
        created_by=user,
        is_active=True
    )
    return user


@pytest.fixture
def sample_event(db, organizer_user):
    organizer = organizer_user.organizers.first()
    event = Event.objects.create(
        organizer=organizer,
        name='Tech Conference 2025',
        description='A test tech conference',
        date=timezone.now() + timezone.timedelta(days=10),
        location='Bangalore',
        is_published=True,
        is_active=True
    )
    TicketType.objects.create(
        event=event,
        name='VIP Ticket',
        price=500.00,
        quantity_available=10,
        stripe_price_id='price_vip_test'
    )
    return event


@pytest.mark.django_db
def test_create_event_redirects_without_organizer_profile(client, attendee_user):
    client.force_login(attendee_user)
    url = reverse('create-event')
    response = client.get(url)
    # Should redirect to organizer-create
    assert response.status_code == 302
    assert reverse('organizer-create') in response.url


@pytest.mark.django_db
def test_create_event_accessible_with_organizer_profile(client, organizer_user):
    client.force_login(organizer_user)
    url = reverse('create-event')
    response = client.get(url)
    assert response.status_code == 200


@pytest.mark.django_db
def test_ticket_preview_without_qr_code_does_not_crash(client, attendee_user, sample_event):
    client.force_login(attendee_user)
    rsvp = RSVP.objects.create(
        event=sample_event,
        attendee=attendee_user,
        ticket_qty=1,
        total_charge=500.00,
        is_active=True,
        transaction_id='test_txn_no_qr'
    )
    url = reverse('preview-ticket', kwargs={'rsvp_id': str(rsvp.id)})
    response = client.get(url)
    assert response.status_code == 200
    assert 'QR code generating...' in response.content.decode()


@pytest.mark.django_db
def test_monthly_growth_data_uses_three_queries(
    django_assert_num_queries, organizer_user, sample_event
):
    from events.views import monthly_growth_data
    from payments.models import Transaction

    attendee = User.objects.create_user(
        username='growth_attendee',
        email='growth@example.com',
        password='testpassword',
    )
    ticket = sample_event.tickettype_set.first()
    RSVP.objects.create(
        event=sample_event,
        attendee=attendee,
        ticket_qty=2,
        total_charge=1000.00,
        is_active=True,
        transaction_id='pi_growth',
    )
    Transaction.objects.create(
        user=attendee,
        ticket_type=ticket,
        currency='INR',
        amount=ticket.price,
        quantity=2,
        payment_status='SUCCESS',
        session_id='cs_growth',
        transaction_id='pi_growth',
    )

    # The whole 12-month series must not scale its query count with months.
    with django_assert_num_queries(3):
        data = monthly_growth_data(organizer_user, months=12)

    assert len(data) == 12
    assert data[-1]['events'] == 1
    assert data[-1]['attendees'] == 1
    assert data[-1]['revenue'] == 1000.0


@pytest.mark.django_db
def test_event_create_requires_authentication(api_client):
    response = api_client.post(
        reverse('event-list'),
        {
            'name': 'Anonymous Event',
            'description': 'should not exist',
            'date': (timezone.now() + timezone.timedelta(days=3)).isoformat(),
        },
        format='json',
    )
    assert response.status_code in (401, 403)
    assert not Event.objects.filter(name='Anonymous Event').exists()


@pytest.mark.django_db
def test_event_create_binds_request_users_organizer(api_client, organizer_user):
    api_client.force_authenticate(user=organizer_user)
    response = api_client.post(
        reverse('event-list'),
        {
            'name': 'Organizer Created Event',
            'description': 'created through the API',
            'date': (timezone.now() + timezone.timedelta(days=3)).isoformat(),
            'is_published': True,
            'is_active': True,
        },
        format='json',
    )
    assert response.status_code == 201
    event = Event.objects.get(name='Organizer Created Event')
    assert event.organizer.user_id == organizer_user.id


@pytest.mark.django_db
def test_event_update_forbidden_for_non_owner(api_client, attendee_user, sample_event):
    api_client.force_authenticate(user=attendee_user)
    response = api_client.patch(
        f'/api/events/detail/{sample_event.id}/',
        {'name': 'Hijacked Event'},
        format='json',
    )
    assert response.status_code == 403
    sample_event.refresh_from_db()
    assert sample_event.name == 'Tech Conference 2025'


@pytest.mark.django_db
def test_event_update_allowed_for_owner(api_client, organizer_user, sample_event):
    api_client.force_authenticate(user=organizer_user)
    response = api_client.patch(
        f'/api/events/detail/{sample_event.id}/',
        {'name': 'Renamed Event'},
        format='json',
    )
    assert response.status_code == 200
    sample_event.refresh_from_db()
    assert sample_event.name == 'Renamed Event'


@pytest.mark.django_db
def test_ticket_type_create_forbidden_for_non_owner(
    api_client, attendee_user, sample_event
):
    api_client.force_authenticate(user=attendee_user)
    response = api_client.post(
        reverse('tickettype-list'),
        {
            'event': sample_event.id,
            'name': 'Injected Ticket',
            'price': '10.00',
            'quantity_available': 5,
        },
        format='json',
    )
    assert response.status_code == 403
    assert not TicketType.objects.filter(name='Injected Ticket').exists()


@pytest.mark.django_db
def test_rsvp_detail_scoped_to_owner_or_organizer(
    api_client, attendee_user, organizer_user, sample_event
):
    rsvp = RSVP.objects.create(
        event=sample_event,
        attendee=attendee_user,
        ticket_qty=1,
        is_active=True,
        transaction_id='pi_scope',
    )
    other = User.objects.create_user(
        username='other_user',
        email='other@example.com',
        password='testpassword',
    )

    api_client.force_authenticate(user=other)
    assert api_client.get(reverse('rsvp-detail', args=[rsvp.id])).status_code == 404

    api_client.force_authenticate(user=attendee_user)
    assert api_client.get(reverse('rsvp-detail', args=[rsvp.id])).status_code == 200

    api_client.force_authenticate(user=organizer_user)
    assert api_client.get(reverse('rsvp-detail', args=[rsvp.id])).status_code == 200
