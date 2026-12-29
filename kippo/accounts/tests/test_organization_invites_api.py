"""Invitations and removing members for organization admins (kiconiaworks/kippo#140)."""

import datetime
from http import HTTPStatus
from unittest import mock

from commons.tests import IsStaffModelAdminTestCaseBase
from django.core import mail
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from projects.models import KippoProject, ProjectColumnSet, ProjectWeeklyEffort
from rest_framework.test import APIClient

from accounts.functions import process_organizationinvites
from accounts.models import KippoOrganization, KippoUser, OrganizationInvite, OrganizationMembership

INVITES_URL = "/api/organization-invites/"
EMAIL = "taro@example.com"


class OrganizationAdminApiTestCaseBase(IsStaffModelAdminTestCaseBase):
    def setUp(self):
        super().setUp()
        self.organization_admin = KippoUser.objects.create(username="organization_admin", is_staff=True)
        self._add_member(self.organization_admin, self.organization, is_admin=True)
        self._add_member(self.organization_admin, self.other_organization)
        self.admin_client = self._client(self.organization_admin)

    def _add_member(self, user: KippoUser, organization: KippoOrganization, **values: object) -> OrganizationMembership:
        return OrganizationMembership.objects.create(
            user=user, organization=organization, created_by=self.github_manager, updated_by=self.github_manager, **values
        )

    @staticmethod
    def _client(user: KippoUser) -> APIClient:
        client = APIClient()
        client.force_authenticate(user=user)
        return client


@override_settings(EMAIL_HOST="smtp.example.com", DEFAULT_FROM_EMAIL="kippo@example.com", HOST_URL="https://kippo.example.com")
class OrganizationInviteApiTestCase(OrganizationAdminApiTestCaseBase):
    def _invite(self, client: APIClient | None = None, email: str = EMAIL, organization: KippoOrganization | None = None):  # noqa: ANN202
        data = {"organization": str((organization or self.organization).pk), "email": email}
        return (client or self.admin_client).post(INVITES_URL, data, format="json")

    def test_invited_person_gets_an_email_and_joins(self):
        response = self._invite(email="Taro@Example.com")
        self.assertEqual(response.status_code, HTTPStatus.CREATED, response.content)
        self.assertTrue(response.json()["email_sent"])
        message = mail.outbox[0]
        self.assertEqual(message.to, [EMAIL])
        self.assertIn(self.organization.name, message.subject)
        self.assertIn("https://kippo.example.com/ui/login", message.body)
        self.assertIn(response.json()["expiration_date"], message.body)

        user = KippoUser.objects.create(username="taro", email="Taro@example.com")
        process_organizationinvites(None, user, None)
        self.assertEqual(list(user.organizations), [self.organization])
        self.assertEqual(self.admin_client.get(INVITES_URL, {"is_complete": "false"}).json()["count"], 0)

    def test_user_of_another_organization_joins(self):
        self.otherstaffuser_with_org.email = EMAIL
        self.otherstaffuser_with_org.save()
        self._invite()
        process_organizationinvites(None, self.otherstaffuser_with_org, None)
        self.assertEqual(set(self.otherstaffuser_with_org.organizations), {self.organization, self.other_organization})

    def test_without_email_the_inviter_gets_the_link(self):
        with override_settings(EMAIL_HOST=""):
            response = self._invite()
        self.assertEqual(response.status_code, HTTPStatus.CREATED)
        self.assertFalse(response.json()["email_sent"])
        self.assertEqual(response.json()["sign_in_url"], "https://kippo.example.com/ui/login")
        self.assertEqual(mail.outbox, [])
        with mock.patch("accounts.invitations.send_mail", side_effect=ConnectionRefusedError):
            self.assertFalse(self._invite(email="other@example.com").json()["email_sent"])

    def test_line_break_in_the_organization_name(self):
        KippoOrganization.objects.filter(pk=self.organization.pk).update(name="Test\r\nBcc: x@example.com")
        self.assertTrue(self._invite().json()["email_sent"])
        self.assertEqual(mail.outbox[0].recipients(), [EMAIL])

    def test_resend_starts_a_new_period(self):
        invite_id = self._invite().json()["id"]
        OrganizationInvite.objects.filter(pk=invite_id).update(expiration_date=timezone.localdate() - datetime.timedelta(days=1))
        self.assertTrue(self.admin_client.get(f"{INVITES_URL}{invite_id}/").json()["is_expired"])
        response = self.admin_client.post(f"{INVITES_URL}{invite_id}/resend/")
        self.assertEqual(response.status_code, HTTPStatus.OK)
        self.assertFalse(response.json()["is_expired"])
        self.assertEqual(response.json()["expiration_date"], (timezone.localdate() + datetime.timedelta(days=7)).isoformat())
        self.assertEqual(len(mail.outbox), 2)

    def test_withdraw(self):
        invite_id = self._invite().json()["id"]
        self.assertEqual(self.admin_client.delete(f"{INVITES_URL}{invite_id}/").status_code, HTTPStatus.NO_CONTENT)
        user = KippoUser.objects.create(username="taro", email=EMAIL)
        process_organizationinvites(None, user, None)
        self.assertFalse(user.organizations.exists())

    def test_used_invitation_is_kept(self):
        invite_id = self._invite().json()["id"]
        OrganizationInvite.objects.filter(pk=invite_id).update(is_complete=True)
        self.assertEqual(self.admin_client.delete(f"{INVITES_URL}{invite_id}/").status_code, HTTPStatus.BAD_REQUEST)
        self.assertEqual(self.admin_client.post(f"{INVITES_URL}{invite_id}/resend/").status_code, HTTPStatus.BAD_REQUEST)

    def test_members_and_invited_people_are_not_invited_again(self):
        self.assertEqual(self._invite().status_code, HTTPStatus.CREATED)
        self.assertIn("email", self._invite(email=EMAIL.upper()).json())
        OrganizationMembership.objects.filter(user=self.staffuser_with_org).update(email="member@example.com")
        self.assertEqual(self._invite(email="member@example.com").status_code, HTTPStatus.BAD_REQUEST)

    def test_only_admins_of_the_organization(self):
        invite_id = self._invite().json()["id"]
        self.assertEqual(self._invite(organization=self.other_organization).status_code, HTTPStatus.BAD_REQUEST)  # member, not admin
        member = self._client(self.staffuser_with_org)
        self.assertEqual(self._invite(member, email="new@example.com").status_code, HTTPStatus.BAD_REQUEST)
        self.assertEqual(member.get(INVITES_URL).json()["count"], 0)
        self.assertEqual(member.delete(f"{INVITES_URL}{invite_id}/").status_code, HTTPStatus.NOT_FOUND)
        self.assertEqual(member.post(f"{INVITES_URL}{invite_id}/resend/").status_code, HTTPStatus.NOT_FOUND)
        self.assertEqual(APIClient().get(INVITES_URL).status_code, HTTPStatus.UNAUTHORIZED)
        self.assertEqual(self._client(self.superuser_no_org).get(INVITES_URL).json()["count"], 1)

    def test_invitation_created_in_the_admin_is_sent(self):
        self.client.force_login(self.organization_admin)
        self.client.post(reverse("admin:accounts_organizationinvite_add"), {"organization": str(self.organization.pk), "email": EMAIL})
        self.assertEqual([message.to for message in mail.outbox], [[EMAIL]])


class RemoveMemberApiTestCase(OrganizationAdminApiTestCaseBase):
    def _remove(self, client: APIClient, user: KippoUser, organization: KippoOrganization | None = None) -> int:
        return client.delete(f"/api/organizations/{(organization or self.organization).pk}/members/{user.pk}/").status_code

    def test_member_is_removed_and_the_effort_stays(self):
        project = KippoProject.objects.create(
            name="project", organization=self.organization, columnset=ProjectColumnSet.objects.first(), created_by=self.github_manager
        )
        ProjectWeeklyEffort.objects.create(project=project, user=self.staffuser_with_org, week_start=datetime.date(2026, 12, 21), hours=8)
        self.assertEqual(self._remove(self.admin_client, self.staffuser_with_org), HTTPStatus.NO_CONTENT)
        self.assertFalse(self.staffuser_with_org.organizations.exists())
        self.assertTrue(KippoUser.objects.filter(pk=self.staffuser_with_org.pk).exists())
        self.assertEqual(ProjectWeeklyEffort.objects.filter(user=self.staffuser_with_org).count(), 1)
        self.assertEqual(self._client(self.staffuser_with_org).get("/api/projects/").json()["count"], 0)

    def test_last_admin_stays(self):
        self.assertEqual(self._remove(self.admin_client, self.organization_admin), HTTPStatus.BAD_REQUEST)
        OrganizationMembership.objects.filter(user=self.staffuser_with_org).update(is_admin=True)
        self.assertEqual(self._remove(self.admin_client, self.organization_admin), HTTPStatus.NO_CONTENT)

    def test_only_admins_of_the_organization(self):
        self.assertEqual(self._remove(self._client(self.staffuser_with_org), self.organization_admin), HTTPStatus.FORBIDDEN)
        self.assertEqual(self._remove(self.admin_client, self.otherstaffuser_with_org, self.other_organization), HTTPStatus.FORBIDDEN)
        self.assertEqual(self._remove(self.admin_client, self.otherstaffuser_with_org), HTTPStatus.NOT_FOUND)  # not a member

    def test_unassigned_user_of_the_organization_stays(self):
        self.assertEqual(self._remove(self.admin_client, self.organization.get_unassigned_kippouser()), HTTPStatus.NOT_FOUND)
