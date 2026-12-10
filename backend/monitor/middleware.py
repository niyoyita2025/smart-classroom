from django.shortcuts import redirect

from .models import RoomAccount


class RoomAccountAccessMiddleware:
    """Keep room logins inside their own room portal."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = request.user
        if user.is_authenticated and not user.is_staff and not user.is_superuser:
            is_room_account = RoomAccount.objects.filter(user=user, active=True).exists()
            if is_room_account:
                allowed = (
                    request.path.startswith('/room/')
                    or request.path.startswith('/account/')
                    or request.path in ('/login/', '/logout/')
                    or request.path.startswith('/static/')
                    or request.path.startswith('/media/')
                )
                if not allowed:
                    return redirect('room_dashboard')
        return self.get_response(request)
