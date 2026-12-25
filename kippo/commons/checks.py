from urllib.parse import urlsplit

from django.conf import settings
from django.core import checks

LOOPBACK_HOSTS = ("localhost", "127.0.0.1", "::1")


@checks.register()
def check_host_url(app_configs: object, **kwargs) -> list[checks.CheckMessage]:  # noqa: ARG001
    """Links in Slack messages are built from HOST_URL: on a deployment it must be an address that users can open."""
    if settings.DEBUG:
        return []
    host = urlsplit(settings.HOST_URL).hostname
    if host and host not in LOOPBACK_HOSTS:
        return []
    return [
        checks.Warning(
            f"HOST_URL is '{settings.HOST_URL}': links in Slack messages do not work.",
            hint="Set the HOST_URL environment variable to the public origin, for example https://example.com (without URL_PREFIX).",
            id="commons.W001",
        )
    ]
