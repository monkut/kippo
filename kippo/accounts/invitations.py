"""Sending an OrganizationInvite to the invited person (kiconiaworks/kippo#140)."""

import logging
import smtplib
from typing import TYPE_CHECKING

from django.conf import settings
from django.core.mail import send_mail

if TYPE_CHECKING:
    from .models import OrganizationInvite

logger = logging.getLogger(__name__)

SUBJECT = "Kippo: {organization} への招待 / Invitation to {organization}"
BODY = """\
{organization} から Kippo に招待されました。
次のページを開き、このメールアドレス ({email}) の Google アカウントでサインインしてください。

{url}

有効期限: {expiration_date}
心当たりがない場合は、このメールを無視してください。

----

{organization} has invited you to Kippo.
Open this page and sign in with the Google account of this email address ({email}):

{url}

Expires on: {expiration_date}
If you did not expect this invitation, you can ignore this email.
"""


def get_sign_in_url() -> str:
    return f"{settings.HOST_URL}{settings.URL_PREFIX}/ui/login"


def send_invitation_email(invite: "OrganizationInvite") -> bool:
    """Send the invitation. False when email is not set up (EMAIL_HOST) or the mail server refused it: the inviter passes the link on."""
    if not settings.EMAIL_HOST:
        logger.warning(f"EMAIL_HOST is not set: no email sent for OrganizationInvite({invite.pk})")
        return False
    organization = " ".join(invite.organization.name.split())  # a line break is not allowed in a subject
    values = {"organization": organization, "email": invite.email, "url": get_sign_in_url(), "expiration_date": f"{invite.expiration_date:%Y-%m-%d}"}
    try:
        send_mail(SUBJECT.format(**values), BODY.format(**values), settings.DEFAULT_FROM_EMAIL, [invite.email])
    except (smtplib.SMTPException, OSError):
        logger.exception(f"sending the email for OrganizationInvite({invite.pk}) failed")
        return False
    return True
