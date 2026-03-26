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

    # release expired seats first
    release_expired_reservations()

    theater = get_object_or_404(Theater, id=theater_id)
    seats = Seat.objects.filter(theater=theater)

    if request.method == "POST":

        selected_seats = request.POST.getlist("seats")
        print(selected_seats)

        # ✅ no seat selected
        if not selected_seats:
            messages.error(request, "Please select at least one seat.")
            return redirect("book_seats", theater_id=theater.id)

        last_booking = None
        error_seats = []

        # prevent race condition
        with transaction.atomic():

            for seat_id in selected_seats:

                seat = Seat.objects.select_for_update().get(
                    id=seat_id,
                    theater=theater
                )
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
                    booking = Booking.objects.create(
                        user=request.user,
                        seat=seat,
                        theater=theater,
                        movie=theater.movie
                    )

                    ticket = Ticket.objects.create(booking=booking)
                    print("BOOKING CREATED:", booking)

                    # mark seat booked
                    seat.status = "booked"
                    seat.reserved_until = None
                    seat.save()

                    # send email
                    if request.user.email:
                        send_ticket_email(request.user, booking, ticket)

                    last_booking = booking

                except IntegrityError as e:
                    error_seats.append(seat.seat_number)
                    print("ERROR OCCURRED:", e)

        # show failed seats
        if error_seats:
            messages.error(
                request,
                f"Already booked/reserved: {', '.join(error_seats)}"
            )
            print(last_booking)

        # success redirect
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