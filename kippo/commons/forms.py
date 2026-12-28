from accounts.definitions import DEACTIVATED_USER_MESSAGE
from django.contrib.admin.forms import AdminAuthenticationForm
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError


class KippoAdminAuthenticationForm(AdminAuthenticationForm):
    """Admin login form that tells a deactivated user why the login is refused.

    The message is shown only when the password is correct.
    """

    def get_invalid_login_error(self) -> ValidationError:
        user = get_user_model().objects.filter(username=self.cleaned_data.get("username"), is_active=False).first()
        if user and user.check_password(self.cleaned_data.get("password")):
            return ValidationError(DEACTIVATED_USER_MESSAGE, code="inactive")
        return super().get_invalid_login_error()
