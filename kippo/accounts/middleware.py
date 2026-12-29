from django.conf import settings
from django.contrib import messages
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect
from social_django.middleware import SocialAuthExceptionMiddleware

DEFAULT_LOGIN_ERROR_CODE = "failed"
# By class name: the text shown to the user is in kippo-ui (app/routes/login.tsx), which knows these codes.
LOGIN_ERROR_CODES = {
    "OrganizationInviteExpiredError": "invite_expired",
    "DeactivatedUserError": "deactivated",
}


class KippoSocialAuthExceptionMiddleware(SocialAuthExceptionMiddleware):
    """Send a refused Google sign-in that began in kippo-ui back to its login page, with a code for the reason.

    Sign-ins that began in the Django admin keep the message on the admin login page.
    """

    def process_exception(self, request: HttpRequest, exception: Exception) -> HttpResponse | None:
        response = super().process_exception(request, exception)
        ui_url = f"{settings.URL_PREFIX}/ui/"
        next_url = request.session.get("next") if hasattr(request, "session") else None
        if response is None or not str(next_url or "").startswith(ui_url):
            return response
        list(messages.get_messages(request))  # shown by kippo-ui, not on the next admin page
        code = LOGIN_ERROR_CODES.get(type(exception).__name__, DEFAULT_LOGIN_ERROR_CODE)
        return redirect(f"{ui_url}login?error={code}")
