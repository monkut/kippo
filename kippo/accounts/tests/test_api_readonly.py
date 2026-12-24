"""Read-only API accounts for programs (`KippoUser.is_api_readonly`)."""

import re
import uuid
from http import HTTPStatus

from commons.authentication import API_READONLY_MESSAGE
from commons.tests import DEFAULT_FIXTURES, setup_basic_project
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.http import HttpResponse
from django.test import TestCase, override_settings
from drf_spectacular.generators import EndpointEnumerator
from rest_framework.test import APIClient

from accounts.models import EmailDomain, KippoUser, OrganizationInvite, OrganizationMembership

PASSWORD = "x9-Quiet-Lamp-42"  # noqa: S105
PUBLIC_WRITE_PATHS = {"/api/token/", "/api/token/refresh/", "/api/token/cli/"}


class ApiReadonlyTestCase(TestCase):
    fixtures = DEFAULT_FIXTURES

    def setUp(self):
        created = setup_basic_project()
        self.organization = created["KippoOrganization"]
        self.project = created["KippoProject"]
        self.superuser = KippoUser.objects.create_superuser("readonly-test-superuser", password=PASSWORD)
        self.staff_domain = EmailDomain.objects.create(
            organization=self.organization,
            domain="staff.example.com",
            is_staff_domain=True,
            created_by=self.superuser,
            updated_by=self.superuser,
        )
        self.user = KippoUser.objects.create_user("reader", password=PASSWORD, is_api_readonly=True)
        self.membership = OrganizationMembership.objects.create(
            user=self.user, organization=self.organization, created_by=self.superuser, updated_by=self.superuser
        )
        self.client = APIClient()

    def _sign_in(self) -> dict:
        response = self.client.post(f"{settings.URL_PREFIX}/api/token/", {"username": "reader", "password": PASSWORD}, format="json")
        self.assertEqual(response.status_code, HTTPStatus.OK)
        tokens = response.json()
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {tokens['access']}")
        return tokens

    def _assert_every_write_is_refused(self) -> None:
        writes = [
            (path, method)
            for path, _, method, _ in EndpointEnumerator().get_api_endpoints()
            if method in {"POST", "PUT", "PATCH", "DELETE"} and path not in PUBLIC_WRITE_PATHS
        ]
        self.assertGreater(len(writes), 50)
        for path, method in writes:
            with self.subTest(path=path, method=method):
                url = re.sub(r"\{\w+\}", "1" if "weeklyeffort" in path else str(uuid.uuid4()), path)
                response = self.client.generic(method, f"{settings.URL_PREFIX}{url}", "{}", content_type="application/json")
                self.assertEqual(response.status_code, HTTPStatus.FORBIDDEN)
                self.assertEqual(response.json()["detail"], str(API_READONLY_MESSAGE))

    def test_reads_projects_and_repositories(self):
        self._sign_in()
        response = self.client.get(f"{settings.URL_PREFIX}/api/projects/summary/")
        self.assertEqual(response.status_code, HTTPStatus.OK)
        self.assertIn(str(self.project.pk), [row["id"] for row in response.json()["results"]])
        response = self.client.get(f"{settings.URL_PREFIX}/api/projects/{self.project.pk}/github-repositories/")
        self.assertEqual(response.status_code, HTTPStatus.OK)

    def test_token_refresh_works(self):
        tokens = self._sign_in()
        response = self.client.post(f"{settings.URL_PREFIX}/api/token/refresh/", {"refresh": tokens["refresh"]}, format="json")
        self.assertEqual(response.status_code, HTTPStatus.OK)

    def test_every_write_is_refused_with_token(self):
        self._sign_in()
        self._assert_every_write_is_refused()

    def test_every_write_is_refused_with_session(self):
        self.client.force_login(self.user, backend="django.contrib.auth.backends.ModelBackend")
        self._assert_every_write_is_refused()

    @override_settings(API_TOKEN_PERMISSIONS=False)
    def test_flag_applies_to_tokens_already_issued(self):
        KippoUser.objects.filter(pk=self.user.pk).update(is_api_readonly=False)
        self._sign_in()
        url = f"{settings.URL_PREFIX}/api/projects/{self.project.pk}/"
        self.assertEqual(self.client.patch(url, {"name": "renamed"}, format="json").status_code, HTTPStatus.OK)
        KippoUser.objects.filter(pk=self.user.pk).update(is_api_readonly=True)
        self.assertEqual(self.client.patch(url, {"name": "again"}, format="json").status_code, HTTPStatus.FORBIDDEN)

    def test_membership_and_invite_do_not_grant_staff(self):
        self.user.refresh_from_db()
        self.assertFalse(self.user.is_staff)
        invite = OrganizationInvite.objects.create(
            organization=self.organization, email="reader@staff.example.com", created_by=self.superuser, updated_by=self.superuser
        )
        invite.create_organizationmembership(self.user)
        self.user.refresh_from_db()
        self.assertFalse(self.user.is_staff)

    def test_saving_the_membership_keeps_a_revoked_account_inactive(self):
        self.user.is_active = False
        self.user.save()
        self.membership.user = self.user
        self.membership.save()
        self.user.refresh_from_db()
        self.assertFalse(self.user.is_active)

    def test_membership_save_with_a_stale_user_keeps_the_flag(self):
        KippoUser.objects.filter(pk=self.user.pk).update(is_api_readonly=False)
        membership = OrganizationMembership.objects.select_related("user").get(pk=self.membership.pk)
        KippoUser.objects.filter(pk=self.user.pk).update(is_api_readonly=True)
        with self.assertRaises(IntegrityError), transaction.atomic():
            membership.save()
        self.user.refresh_from_db()
        self.assertTrue(self.user.is_api_readonly)
        self.assertFalse(self.user.is_staff)

    def test_database_refuses_readonly_staff(self):
        for field in ("is_staff", "is_superuser"):
            with self.subTest(field=field), self.assertRaises(IntegrityError), transaction.atomic():
                KippoUser.objects.filter(pk=self.user.pk).update(**{field: True})

    def _post_user_admin(self, **permissions: str) -> HttpResponse:
        self.client.force_login(self.superuser, backend="django.contrib.auth.backends.ModelBackend")
        data = {"username": "reader", "date_joined_0": "2026-12-24", "date_joined_1": "00:00:00", "is_active": "on", **permissions}
        return self.client.post(f"{settings.URL_PREFIX}/admin/accounts/kippouser/{self.user.pk}/change/", data)

    def test_admin_sets_the_flag(self):
        KippoUser.objects.filter(pk=self.user.pk).update(is_api_readonly=False)
        self.assertEqual(self._post_user_admin(is_api_readonly="on").status_code, HTTPStatus.FOUND)
        self.user.refresh_from_db()
        self.assertTrue(self.user.is_api_readonly)

    def test_validation_refuses_readonly_staff(self):
        self.user.is_staff = True
        with self.assertRaisesMessage(ValidationError, "An API read-only user cannot have staff or superuser status."):
            self.user.full_clean()
