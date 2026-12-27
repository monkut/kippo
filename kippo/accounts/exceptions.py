from social_core.exceptions import AuthException


class OrganizationConfigurationError(Exception):
    pass


class OrganizationInviteExpiredError(AuthException):
    """Raised in the social-auth pipeline when every pending invite for the login email has expired.

    `SocialAuthExceptionMiddleware` turns it into a login-page error message.
    """

    def __str__(self) -> str:
        """The library shows only general messages; this text is written for the person signing in."""
        return self.detail
