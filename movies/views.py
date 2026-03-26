from django.shortcuts import render, redirect, get_object_or_404
from .models import Movie, Theater, Seat, Booking, Ticket
from django.contrib.auth.decorators import login_required
from django.db import IntegrityError
from .filters import MovieFilter
from .utils import send_ticket_email
from django.utils import timezone
from datetime import timedelta
from .services import release_expired_reservations
from django.contrib import messages
from django.db import transaction
from django.db.models import Count, Sum, F
from django.contrib.admin.views.decorators import staff_member_required



@login_required
def reserve_seats(request, theater_id):

    theater = get_object_or_404(Theater, id=theater_id)

    selected_seats = request.POST.getlist("seats")

    if not selected_seats:
        messages.error(request, "Select seats first")
        return redirect("book_seats", theater_id=theater.id)

    reserved_ids = []

    with transaction.atomic():

        for seat_id in selected_seats:

            seat = Seat.objects.select_for_update().get(
                id=seat_id,
                theater=theater
            )

            # already booked
            if seat.status == "booked":
                continue

            # reserved by someone else
            if seat.status == "reserved" and not seat.is_reserved_expired():
                continue

            # ✅ reserve seat for 5 minutes
            seat.status = "reserved"
            seat.reserved_until = timezone.now() + timedelta(minutes=5)
            seat.save()

            reserved_ids.append(seat.id)

    # store in session
    request.session["reserved_seats"] = reserved_ids

    return redirect("confirm_booking", theater_id=theater.id)


@staff_member_required
def admin_dashboard(request):

    # TOTAL BOOKINGS
    total_bookings = Booking.objects.count()

    # TOTAL REVENUE
    total_revenue = Booking.objects.aggregate(
        revenue=Sum(F('theater__price'))
    )['revenue'] or 0

    # MOST POPULAR MOVIES
    popular_movies = (
        Booking.objects
        .values('movie__name')
        .annotate(total=Count('id'))
        .order_by('-total')[:5]
    )

    # BUSIEST THEATERS
    busiest_theaters = (
        Booking.objects
        .values('theater__name')
        .annotate(total=Count('id'))
        .order_by('-total')[:5]
    )

    context = {
        "total_bookings": total_bookings,
        "total_revenue": total_revenue,
        "popular_movies": list(popular_movies),
        "busiest_theaters": list(busiest_theaters),
    }

    return render(request, "admin/dashboard.html", context)

def movie_list(request):
    search_query = request.GET.get('search')
    movies = Movie.objects.all()

    if search_query:
        movies = movies.filter(name__icontains=search_query)

    movie_filter = MovieFilter(request.GET, queryset=movies)

    return render(request, 'movies/movie_list.html', {
        'filter': movie_filter,
        'movies': movie_filter.qs
    })


def movie_detail(request, movie_id):
    movie = get_object_or_404(Movie, id=movie_id)
    theaters = movie.theaters.all()

    return render(request, 'movies/movie_detail.html', {
        'movie': movie,
        'theaters': theaters
    })


def theater_list(request, movie_id):
    movie = get_object_or_404(Movie, id=movie_id)
    theaters = Theater.objects.filter(movie=movie)

    return render(request, 'movies/theater_list.html', {
        'movie': movie,
        'theaters': theaters
    })


# ✅ BOOK SEATS + AUTO TICKET

@login_required(login_url='/login/')
def book_seats(request, theater_id):

    # ✅ release expired reservations first
    release_expired_reservations()

    theater = get_object_or_404(Theater, id=theater_id)
    seats = Seat.objects.filter(theater=theater)

    if request.method == "POST":

        selected_seats = request.POST.getlist("seats")

        # ✅ No seat selected
        if not selected_seats:
            messages.error(request, "Please select at least one seat.")
            return redirect("book_seats", theater_id=theater.id)

        error_seats = []
        last_booking = None

        # ✅ Prevent race conditions
        with transaction.atomic():

            # 🔥 LOCK ALL SELECTED SEATS AT ONCE (Performance Fix)
            locked_seats = Seat.objects.select_for_update().filter(
                id__in=selected_seats,
                theater=theater
            )

            # ✅ Security check (prevent fake seat IDs)
            if locked_seats.count() != len(selected_seats):
                messages.error(request, "Invalid seat selection.")
                return redirect("book_seats", theater_id=theater.id)

            for seat in locked_seats:

                print("Seat status:", seat.status)

                # already booked
                if seat.status == "booked":
                    error_seats.append(seat.seat_number)
                    continue

                # reserved by someone else
                if seat.status == "reserved" and not seat.is_reserved_expired():
                    error_seats.append(seat.seat_number)
                    continue

                try:
                    # ✅ Create booking
                    booking = Booking.objects.create(
                        user=request.user,
                        seat=seat,
                        theater=theater,
                        movie=theater.movie
                    )

                    # ✅ Create ticket
                    ticket = Ticket.objects.create(booking=booking)

                    # ✅ Update seat efficiently
                    seat.status = "booked"
                    seat.reserved_until = None
                    seat.save(update_fields=["status", "reserved_until"])

                    # ✅ Send email safely (won’t break booking)
                    try:
                        if request.user.email:
                            send_ticket_email(request.user, booking, ticket)
                    except Exception as e:
                        print("Email failed:", e)

                    last_booking = booking

                except IntegrityError as e:
                    error_seats.append(seat.seat_number)
                    print("ERROR OCCURRED:", e)

        # ✅ Show failed seats
        if error_seats:
            messages.error(
                request,
                f"Already booked/reserved: {', '.join(error_seats)}"
            )

        # ✅ Success redirect
        if last_booking:
            messages.success(request, "Booking successful!")
            return redirect("ticket", booking_id=last_booking.id)

        return redirect("book_seats", theater_id=theater.id)

    return render(request, "movies/seat_selection.html", {
        "theater": theater,
        "seats": seats
    })
    
    
    
# ✅ TICKET VIEW
@login_required
def ticket_view(request, booking_id):

    booking = get_object_or_404(
        Booking,
        id=booking_id,
        user=request.user
    )

    ticket = get_object_or_404(Ticket, booking=booking)

    return render(request, "movies/ticket.html", {
        "booking": booking,
        "ticket": ticket
    })
    
    
    
    



@login_required
def confirm_booking(request, theater_id):

    theater = get_object_or_404(Theater, id=theater_id)
    

    # seats stored during reservation
    reserved_ids = request.session.get("reserved_seats")

    if not reserved_ids:
        messages.error(request, "No reserved seats found.")
        return redirect("movie_list")

    seats = Seat.objects.filter(
        id__in=reserved_ids,
        theater=theater
    )

    last_booking = None

    # ✅ atomic booking
    with transaction.atomic():

        for seat in seats.select_for_update():

            # ensure still reserved
            if seat.status != "reserved":
                continue

            booking = Booking.objects.create(
                user=request.user,
                seat=seat,
                theater=theater,
                movie=theater.movie
            )

            ticket = Ticket.objects.create(booking=booking)

            # mark booked
            seat.status = "booked"
            seat.reserved_until = None
            seat.save()

            # send email
            if request.user.email:
                send_ticket_email(request.user, booking, ticket)

            last_booking = booking

    # clear session
    del request.session["reserved_seats"]

    if last_booking:
        return redirect("ticket", booking_id=last_booking.id)

    messages.error(request, "Booking failed.")
    return redirect("movie_list")