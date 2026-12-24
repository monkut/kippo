"""Permissions carried in the access token (`accounts.tokens`, kiconiaworks/kippo#116)."""

from http import HTTPStatus

from commons.tests import DEFAULT_FIXTURES, setup_basic_project
from django.conf import settings
from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import AccessToken, RefreshToken

from accounts.models import KippoOrganization, KippoUser, OrganizationMembership
from accounts.tokens import PERMISSIONS_CLAIM

PASSWORD = "x9-Quiet-Lamp-42"  # noqa: S105


@override_settings(API_TOKEN_PERMISSIONS=True)
class TokenPermissionsTestCase(TestCase):
    fixtures = DEFAULT_FIXTURES

    def setUp(self):
        created = setup_basic_project()
        self.organization = created["KippoOrganization"]
        self.project = created["KippoProject"]
        self.project_url = f"/api/projects/{self.project.pk}/"
        self.superuser = KippoUser.objects.create_superuser("token-test-superuser", password=PASSWORD)
        self.user = KippoUser.objects.create_user("member", password=PASSWORD, email="member@example.com", first_name="Mem")
        self.membership = self._add_membership(self.organization)
        self.client = APIClient()
        self.tokens = self._sign_in()

    def _add_membership(self, organization: KippoOrganization) -> OrganizationMembership:
        return OrganizationMembership.objects.create(user=self.user, organization=organization, created_by=self.superuser, updated_by=self.superuser)

    def _use(self, tokens: dict) -> dict:
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {tokens['access']}")
        return tokens

    def _sign_in(self, username: str = "member") -> dict:
        self.client.credentials()
        response = self.client.post(f"{settings.URL_PREFIX}/api/token/", {"username": username, "password": PASSWORD}, format="json")
        return self._use(response.json())

    def _refresh(self) -> dict:
        response = self.client.post(f"{settings.URL_PREFIX}/api/token/refresh/", {"refresh": self.tokens["refresh"]}, format="json")
        self.assertEqual(response.status_code, HTTPStatus.OK)
        return self._use(response.json())

    def _get_status(self, url: str) -> int:
        return self.client.get(f"{settings.URL_PREFIX}{url}").status_code

    def _get_queries(self, url: str) -> list[str]:
        with CaptureQueriesContext(connection) as queries:
            self.assertEqual(self._get_status(url), HTTPStatus.OK)
        return [query["sql"] for query in queries.captured_queries]

    def test_requests_do_no_user_or_membership_query(self):
        for url in ("/api/projects/summary/", self.project_url, f"{self.project_url}github-repositories/", "/api/organizations/"):
            with self.subTest(url=url):
                queries = self._get_queries(url)
                self.assertFalse([sql for sql in queries if 'FROM "accounts_kippouser"' in sql])
                self.assertFalse([sql for sql in queries if sql.startswith("SELECT") and 'FROM "accounts_organizationmembership"' in sql[:200]])

    def test_query_counts(self):
        self.assertEqual(len(self._get_queries("/api/projects/summary/")), 2)
        self.assertEqual(len(self._get_queries(f"{self.project_url}github-repositories/")), 2)
        self.assertEqual(len(self._get_queries(self.project_url)), 8)
        with CaptureQueriesContext(connection) as queries:
            self.client.patch(f"{settings.URL_PREFIX}{self.project_url}", {"name": "renamed"}, format="json")
        self.assertEqual(len([q for q in queries.captured_queries if "SAVEPOINT" not in q["sql"]]), 12)

    def test_other_user_fields_load_with_one_query(self):
        with CaptureQueriesContext(connection) as queries:
            data = self.client.get(f"{settings.URL_PREFIX}/api/auth/me/").json()
        self.assertEqual((data["username"], data["email"], data["first_name"]), ("member", "member@example.com", "Mem"))
        self.assertEqual(len([q for q in queries.captured_queries if 'FROM "accounts_kippouser"' in q["sql"]]), 1)

    def test_organization_scoping(self):
        other = KippoOrganization.objects.create(
            name="other-org", github_organization_name="other-org", created_by=self.superuser, updated_by=self.superuser
        )
        self.project.organization = other
        self.project.save()
        url = f"{self.project_url}github-repositories/"
        self.assertEqual(self._get_status(self.project_url), HTTPStatus.NOT_FOUND)
        self.assertEqual(self._get_status(url), HTTPStatus.FORBIDDEN)
        self._sign_in("token-test-superuser")
        self.assertEqual(self._get_status(self.project_url), HTTPStatus.OK)
        self.assertEqual(self._get_status(url), HTTPStatus.OK)

    def test_writes_are_recorded_for_the_user(self):
        response = self.client.patch(f"{settings.URL_PREFIX}{self.project_url}", {"name": "renamed"}, format="json")
        self.assertEqual(response.status_code, HTTPStatus.OK)
        self.project.refresh_from_db()
        self.assertEqual((self.project.name, self.project.updated_by), ("renamed", self.user))

    def test_refresh_reads_the_permissions_again(self):
        self.membership.delete()
        self.assertEqual(self._get_status(self.project_url), HTTPStatus.OK)  # until the access token ends
        KippoUser.objects.filter(pk=self.user.pk).update(is_api_readonly=True, is_staff=False)
        self.tokens = self._refresh()
        self.assertEqual(self._get_status(self.project_url), HTTPStatus.NOT_FOUND)
        self.user.refresh_from_db()
        self._add_membership(self.organization)
        self._refresh()
        self.assertEqual(self._get_status(self.project_url), HTTPStatus.OK)
        response = self.client.patch(f"{settings.URL_PREFIX}{self.project_url}", {"name": "renamed"}, format="json")
        self.assertEqual(response.status_code, HTTPStatus.FORBIDDEN)

    def test_inactive_user_cannot_refresh(self):
        KippoUser.objects.filter(pk=self.user.pk).update(is_active=False)
        response = self.client.post(f"{settings.URL_PREFIX}/api/token/refresh/", {"refresh": self.tokens["refresh"]}, format="json")
        self.assertEqual(response.status_code, HTTPStatus.UNAUTHORIZED)

    def test_refresh_token_does_not_carry_permissions(self):
        self.assertNotIn(PERMISSIONS_CLAIM, RefreshToken(self.tokens["refresh"]))

    def test_token_without_permissions_uses_the_lookup(self):
        self._use({"access": str(RefreshToken.for_user(self.user).access_token)})
        self.assertEqual(self._get_status(self.project_url), HTTPStatus.OK)

    def test_setting_off(self):
        with override_settings(API_TOKEN_PERMISSIONS=False):
            KippoUser.objects.filter(pk=self.user.pk).update(is_api_readonly=True, is_staff=False)
            response = self.client.patch(f"{settings.URL_PREFIX}{self.project_url}", {"name": "renamed"}, format="json")
            self.assertEqual(response.status_code, HTTPStatus.FORBIDDEN)  # claims of an earlier token are ignored
            self.assertNotIn(PERMISSIONS_CLAIM, AccessToken(self._sign_in()["access"]))
