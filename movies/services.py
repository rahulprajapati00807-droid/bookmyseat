from django.utils import timezone
from .models import Seat




def release_expired_reservations():
    """
    Release seats whose reservation time has expired
    (Optimized bulk update)
    """

    expired_count = Seat.objects.filter(
        status='reserved',
        reserved_until__lt=timezone.now()
    ).update(
        status='available',
        reserved_until=None
    )

    return expired_count