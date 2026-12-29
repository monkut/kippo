"""Organization settings and email domains for organization admins (kiconiaworks/kippo#138)."""

from http import HTTPStatus
from unittest import mock

import dns.resolver
from commons.tests import IsStaffModelAdminTestCaseBase
from rest_framework.test import APIClient

from accounts.functions import process_organization_email_domains
from accounts.models import Country, EmailDomain, KippoOrganization, KippoUser, OrganizationMembership

DOMAINS_URL = "/api/organization-email-domains/"


class OrganizationAdminApiTestCaseBase(IsStaffModelAdminTestCaseBase):
    def setUp(self):
        super().setUp()
        self.organization_admin = KippoUser.objects.create(username="organization_admin", is_staff=True)
        for organization, is_admin in ((self.organization, True), (self.other_organization, False)):
            OrganizationMembership.objects.create(
                user=self.organization_admin,
                organization=organization,
                is_admin=is_admin,
                created_by=self.github_manager,
                updated_by=self.github_manager,
            )
        self.settings_url = f"/api/organizations/{self.organization.pk}/settings/"
        self.other_settings_url = f"/api/organizations/{self.other_organization.pk}/settings/"

    def _client(self, user: KippoUser) -> APIClient:
        client = APIClient()
        client.force_authenticate(user=user)
        return client


class OrganizationSettingsApiTestCase(OrganizationAdminApiTestCaseBase):
    def test_admin_changes_settings(self):
        country = Country.objects.create(name="Japan", alpha_2="JP", alpha_3="JPN", country_code="392", region="Asia")
        changes = {
            "day_workhours": 8,
            "fiscalyear_start_month": 1,
            "timezone_name": "America/New_York",
            "default_holiday_country": "JPN",
            "weekly_effort_close_offset_days": 10,
            "weekly_project_time_deadline": "18:00:00",
            "project_assignment_member_soft_ceiling": 90,
        }
        response = self._client(self.organization_admin).patch(self.settings_url, changes, format="json")
        self.assertEqual(response.status_code, HTTPStatus.OK, response.content)
        self.assertLessEqual(changes.items(), response.json().items())
        organization = KippoOrganization.objects.get(pk=self.organization.pk)
        self.assertEqual(organization.day_workhours, 8)
        self.assertEqual(organization.default_holiday_country, country)
        self.assertEqual(organization.updated_by, self.organization_admin)

    def test_invalid_values_are_refused(self):
        client = self._client(self.organization_admin)
        for field, value in (
            ("timezone_name", "Asia/Nowhere"),
            ("weekly_effort_close_offset_days", 6),
            ("project_assignment_member_soft_ceiling", 101),
            ("fiscalyear_start_month", 13),
            ("day_workhours", 0),
            ("default_holiday_country", "XXX"),
            ("google_forms_project_survey_url", "https://example.com/form"),
            ("name", ""),
        ):
            with self.subTest(field=field):
                response = client.patch(self.settings_url, {field: value}, format="json")
                self.assertEqual(response.status_code, HTTPStatus.BAD_REQUEST)
                self.assertIn(field, response.json())

    def test_only_admins_of_the_organization(self):
        for user, url, expected in (
            (self.organization_admin, self.settings_url, HTTPStatus.OK),
            (self.organization_admin, self.other_settings_url, HTTPStatus.FORBIDDEN),  # member, not admin
            (self.staffuser_with_org, self.settings_url, HTTPStatus.FORBIDDEN),
            (self.staffuser2_no_org, self.settings_url, HTTPStatus.FORBIDDEN),
            (self.superuser_no_org, self.other_settings_url, HTTPStatus.OK),
        ):
            with self.subTest(user=user.username, url=url):
                client = self._client(user)
                self.assertEqual(client.get(url).status_code, expected)
                self.assertEqual(client.patch(url, {"day_workhours": 6}, format="json").status_code, expected)
        self.assertEqual(APIClient().get(self.settings_url).status_code, HTTPStatus.UNAUTHORIZED)

    def test_secrets_are_not_returned_and_cannot_be_set(self):
        KippoOrganization.objects.filter(pk=self.organization.pk).update(slack_api_token="xoxb-token", slack_signing_secret="signing")  # noqa: S106
        client = self._client(self.organization_admin)
        body = client.get(self.settings_url).content.decode()
        for secret in ("xoxb-token", "signing", "secret", "listener_api_key"):
            self.assertNotIn(secret, body)
        client.patch(self.settings_url, {"slack_api_token": "changed", "github_organization_name": "changed"}, format="json")
        organization = KippoOrganization.objects.get(pk=self.organization.pk)
        self.assertEqual(organization.slack_api_token, "xoxb-token")
        self.assertNotEqual(organization.github_organization_name, "changed")

    def test_organization_list_says_which_ones_the_user_administers(self):
        organizations = self._client(self.organization_admin).get("/api/organizations/").json()["organizations"]
        self.assertEqual({o["name"]: o["is_admin"] for o in organizations}, {self.organization.name: True, self.other_organization.name: False})


class OrganizationEmailDomainApiTestCase(OrganizationAdminApiTestCaseBase):
    DOMAIN = "new-domain.example.com"

    def _add(self, user: KippoUser | None = None, **values: str):  # noqa: ANN202
        data = {"organization": str(self.organization.pk), "domain": self.DOMAIN, **values}
        return self._client(user or self.organization_admin).post(DOMAINS_URL, data, format="json")

    def _sign_in(self) -> KippoUser:
        user = KippoUser.objects.create(username="new_user", email=f"new@{self.DOMAIN}")
        process_organization_email_domains(None, user, None)
        return user

    def _verify(self, domain_id: int, records: list[str] | Exception):  # noqa: ANN202
        result = {"side_effect": records} if isinstance(records, Exception) else {"return_value": [mock.Mock(strings=[r.encode()]) for r in records]}
        with mock.patch("accounts.domain_verification.dns.resolver.resolve", **result) as resolve:
            response = self._client(self.organization_admin).post(f"{DOMAINS_URL}{domain_id}/verify/")
        self.assertEqual(resolve.call_args.args, (f"_kippo-verification.{self.DOMAIN}", "TXT"))
        return response

    def test_new_domain_has_no_effect_until_it_is_verified(self):
        response = self._add(domain=self.DOMAIN.upper())
        self.assertEqual(response.status_code, HTTPStatus.CREATED, response.content)
        domain = response.json()
        self.assertFalse(domain["is_verified"])
        self.assertEqual(domain["domain"], self.DOMAIN)
        user = self._sign_in()
        self.assertFalse(user.organizations.exists())

        for records in ([], ["other"], dns.resolver.NXDOMAIN()):
            self.assertEqual(self._verify(domain["id"], records).status_code, HTTPStatus.BAD_REQUEST)
        response = self._verify(domain["id"], ["other", domain["verification_token"]])
        self.assertEqual(response.status_code, HTTPStatus.OK)
        self.assertTrue(response.json()["is_verified"])
        process_organization_email_domains(None, user, None)
        self.assertEqual(list(user.organizations), [self.organization])

    def test_unverified_domain_is_not_accepted_for_a_membership(self):
        EmailDomain.objects.create(organization=self.organization, domain=self.DOMAIN, verified_datetime=None)
        self.assertNotIn(self.DOMAIN, [d.domain for d in self.organization.email_domains])

    def test_domain_of_a_superuser_counts_as_verified(self):
        EmailDomain.objects.create(organization=self.organization, domain=self.DOMAIN)
        self.assertEqual(list(self._sign_in().organizations), [self.organization])

    def test_invalid_and_duplicate_domains(self):
        self.assertEqual(self._add(domain="invalid").status_code, HTTPStatus.BAD_REQUEST)
        self.assertEqual(self._add().status_code, HTTPStatus.CREATED)
        self.assertEqual(self._add().status_code, HTTPStatus.BAD_REQUEST)

    def test_values_set_by_kippo_are_ignored_in_a_request(self):
        domain = self._add(verified_datetime="2026-01-01T00:00:00Z", verification_token="chosen").json()  # noqa: S106
        self.assertFalse(domain["is_verified"])
        self.assertNotEqual(domain["verification_token"], "chosen")

    def test_only_admins_of_the_organization(self):
        self.assertEqual(self._add(organization=str(self.other_organization.pk)).status_code, HTTPStatus.BAD_REQUEST)
        self.assertEqual(self._add(self.staffuser_with_org).status_code, HTTPStatus.BAD_REQUEST)
        domain_url = f"{DOMAINS_URL}{self._add().json()['id']}/"
        member = self._client(self.staffuser_with_org)
        self.assertEqual(member.get(DOMAINS_URL).json()["count"], 0)
        self.assertEqual(member.delete(domain_url).status_code, HTTPStatus.NOT_FOUND)
        self.assertEqual(member.post(f"{domain_url}verify/").status_code, HTTPStatus.NOT_FOUND)
        self.assertEqual(self._client(self.organization_admin).delete(domain_url).status_code, HTTPStatus.NO_CONTENT)
