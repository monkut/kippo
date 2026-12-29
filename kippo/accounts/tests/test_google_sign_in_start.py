"""Where a Google sign-in starts and where it ends: Django admin, kippo-ui. No network."""

import tempfile
from http import HTTPStatus
from pathlib import Path
from unittest import mock

from commons.tests import DEFAULT_FIXTURES
from django.http import HttpResponse
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from social_core.exceptions import AuthCanceled
from social_django.models import UserSocialAuth

from accounts.exceptions import OrganizationInviteExpiredError
from accounts.models import KippoUser

BEGIN_URL = "/login/google-oauth2/"
COMPLETE_URL = "/complete/google-oauth2/"
UI_PAGE = "/ui/weekly-effort"


@override_settings(SOCIAL_AUTH_GOOGLE_OAUTH2_KEY="key", SOCIAL_AUTH_GOOGLE_OAUTH2_SECRET="secret")  # noqa: S106
class GoogleSignInStartTestCase(TestCase):
    fixtures = DEFAULT_FIXTURES

    def _begin(self, next_url: str) -> None:
        response = self.client.post(BEGIN_URL, {"next": next_url})
        self.assertEqual(response.status_code, HTTPStatus.FOUND)
        self.assertTrue(response.url.startswith("https://accounts.google.com/"), response.url)

    def _complete(self, **auth_complete: object) -> HttpResponse:
        """Google sends the browser back; `auth_complete` is what the sign-in pipeline returns or raises."""
        with mock.patch("social_core.backends.google.GoogleOAuth2.auth_complete", **auth_complete):
            return self.client.get(COMPLETE_URL)

    def test_admin_login_page_starts_the_sign_in_with_a_form(self):
        """The library refuses a link (GET)."""
        self.assertEqual(self.client.get(BEGIN_URL).status_code, HTTPStatus.METHOD_NOT_ALLOWED)
        browser = Client(enforce_csrf_checks=True)
        page = browser.get(reverse("admin:login"))
        self.assertContains(page, f'<form action="{BEGIN_URL}" method="post" id="google-login-form">')
        response = browser.post(BEGIN_URL, {"csrfmiddlewaretoken": browser.cookies["csrftoken"].value})
        self.assertTrue(response.url.startswith("https://accounts.google.com/"), response.url)

    def test_ui_pages_set_the_csrf_cookie_for_the_sign_in_form(self):
        with tempfile.TemporaryDirectory() as ui_dir:
            (Path(ui_dir) / "index.html").write_text("<html></html>")
            with override_settings(STATIC_ROOT=None, UI_STATIC_SOURCE_DIR=ui_dir):
                browser = Client(enforce_csrf_checks=True)
                response = browser.get("/ui/login")
                self.assertEqual(response.status_code, HTTPStatus.OK)
                self.assertEqual(b"".join(response.streaming_content), b"<html></html>")
        self.assertEqual(browser.post(BEGIN_URL).status_code, HTTPStatus.FORBIDDEN)
        token = browser.cookies["csrftoken"].value
        response = browser.post(BEGIN_URL, {"csrfmiddlewaretoken": token, "next": UI_PAGE})
        self.assertEqual(response.status_code, HTTPStatus.FOUND)

    def test_user_returns_to_the_ui_page(self):
        user = KippoUser.objects.create_user(username="taro", email="taro@example.com")
        user.social_user = UserSocialAuth.objects.create(user=user, provider="google-oauth2", uid="1")
        user.is_new = False
        user.backend = "social_core.backends.google.GoogleOAuth2"
        self._begin(UI_PAGE)
        response = self._complete(return_value=user)
        self.assertRedirects(response, UI_PAGE, fetch_redirect_response=False)
        self.assertEqual(self.client.get("/api/token/from-session/").status_code, HTTPStatus.OK)

    def test_other_hosts_are_not_a_target(self):
        self._begin("https://evil.example.com/ui/")
        self.assertEqual(self.client.session["next"], "/admin/")

    def test_refused_ui_sign_in_returns_to_the_ui_login_page(self):
        for error, code in (
            (OrganizationInviteExpiredError(None, "expired"), "invite_expired"),
            (type("DeactivatedUserError", (AuthCanceled,), {})(None), "deactivated"),
            (AuthCanceled(None), "failed"),
        ):
            with self.subTest(code=code):
                self._begin(UI_PAGE)
                response = self._complete(side_effect=error)
                self.assertRedirects(response, f"/ui/login?error={code}", fetch_redirect_response=False)

    def test_refused_admin_sign_in_shows_the_message_on_the_admin_login_page(self):
        self._begin("/admin/")
        response = self._complete(side_effect=OrganizationInviteExpiredError(None, "Your invitation expired."))
        self.assertRedirects(response, "/admin/login/", fetch_redirect_response=False)
        self.assertContains(self.client.get(response.url), "Your invitation expired.")
