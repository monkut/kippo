from http import HTTPStatus
from unittest import mock
from urllib.parse import parse_qs, urlencode, urlparse

from commons.tests import DEFAULT_FIXTURES, setup_basic_project
from django.core import signing
from django.http import HttpResponse
from django.test import Client, TestCase
from django.urls import reverse
from django.utils.html import escape

from ..cli_login import CODE_MAX_AGE_SECONDS, get_code_challenge

CODE_VERIFIER = "v" * 64
STATE = "state-0123456789abcdef"


class CliLoginTestCase(TestCase):
    fixtures = DEFAULT_FIXTURES

    def setUp(self):
        self.user = setup_basic_project()["KippoUser"]
        self.user.is_staff = False  # the approval page is for every Kippo user, not only admin staff
        self.user.save()
        self.client = Client(enforce_csrf_checks=True)

    def _url(self, **params) -> str:
        query = {"port": 50123, "state": STATE, "code_challenge": get_code_challenge(CODE_VERIFIER), **params}
        return f"{reverse('cli_login')}?{urlencode(query)}"

    def _approve(self) -> dict[str, list[str]]:
        self.client.force_login(self.user)
        page = self.client.get(self._url())
        self.assertContains(page, self.user.username)
        response = self.client.post(self._url(), {"csrfmiddlewaretoken": page.context["csrf_token"]})
        self.assertEqual(response.status_code, HTTPStatus.FOUND)
        callback = urlparse(response.url)
        self.assertEqual((callback.scheme, callback.netloc, callback.path), ("http", "127.0.0.1:50123", "/callback"))
        return parse_qs(callback.query)

    def _exchange(self, code: str, code_verifier: str = CODE_VERIFIER) -> HttpResponse:
        return self.client.post(reverse("token_cli"), {"code": code, "code_verifier": code_verifier}, content_type="application/json")

    def test_approved_login_returns_working_tokens(self):
        callback = self._approve()
        self.assertEqual(callback["state"], [STATE])
        tokens = self._exchange(callback["code"][0]).json()
        self.assertEqual(tokens["username"], self.user.username)

        api_client = Client(HTTP_AUTHORIZATION=f"Bearer {tokens['access']}")
        self.assertEqual(api_client.get(reverse("current_user")).json()["username"], self.user.username)
        response = Client().post(reverse("token_refresh"), {"refresh": tokens["refresh"]}, content_type="application/json")
        self.assertEqual(response.status_code, HTTPStatus.OK)

    def test_signed_out_user_goes_to_google_and_back(self):
        response = self.client.get(self._url())
        self.assertContains(response, f'<form action="{reverse("social:begin", args=["google-oauth2"])}" method="post">')
        self.assertContains(response, f'<input type="hidden" name="next" value="{escape(self._url())}">')

    def test_opening_the_page_approves_nothing(self):
        self.client.force_login(self.user)
        self.assertEqual(self.client.get(self._url()).status_code, HTTPStatus.OK)
        self.assertEqual(self.client.post(self._url()).status_code, HTTPStatus.FORBIDDEN)  # no CSRF token

    def test_invalid_requests_are_refused(self):
        self.client.force_login(self.user)
        invalid_params = ({"port": 80}, {"port": "50123@evil.example.com"}, {"state": "short"}, {"code_challenge": "x"}, {"state": f"{STATE}&x=1"})
        for params in invalid_params:
            with self.subTest(params=params):
                self.assertEqual(self.client.get(self._url(**params)).status_code, HTTPStatus.BAD_REQUEST)

    def test_code_needs_its_verifier(self):
        code = self._approve()["code"][0]
        self.assertEqual(self._exchange(code, "w" * 64).status_code, HTTPStatus.FORBIDDEN)

    def test_expired_or_forged_code_is_refused(self):
        code = self._approve()["code"][0]
        forged = signing.dumps({"user_id": str(self.user.pk), "code_challenge": get_code_challenge(CODE_VERIFIER)}, salt="other")
        self.assertEqual(self._exchange(forged).status_code, HTTPStatus.FORBIDDEN)
        with mock.patch("django.core.signing.time.time", return_value=signing.time.time() + CODE_MAX_AGE_SECONDS + 1):
            self.assertEqual(self._exchange(code).status_code, HTTPStatus.FORBIDDEN)

    def test_deactivated_user_gets_no_token(self):
        code = self._approve()["code"][0]
        self.user.is_active = False
        self.user.save()
        self.assertEqual(self._exchange(code).status_code, HTTPStatus.FORBIDDEN)
