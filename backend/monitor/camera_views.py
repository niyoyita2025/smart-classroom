from django.contrib.auth.decorators import login_required, user_passes_test
from django.shortcuts import render


@login_required
@user_passes_test(lambda user: user.is_staff)
def camera_page(request):
    """Live camera view for administrators. The browser asks permission before the camera starts."""
    return render(request, 'monitor/camera.html')
