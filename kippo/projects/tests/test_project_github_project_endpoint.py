"""Tests for POST /api/projects/<id>/github-project/ — create the GitHub organization project (ProjectsV2)."""

from http import HTTPStatus
from unittest.mock import MagicMock, patch

import requests
from accounts.models import KippoOrganization, KippoUser, OrganizationMembership
from commons.tests import DEFAULT_FIXTURES, setup_basic_project
from django.conf import settings
from django.test import TestCase
from ghorgs.exceptions import GithubGraphQLError
from rest_framework.test import APIClient

from projects.models import KippoProject
from projects.services.github_project import GithubProjectAlreadyLinkedError, create_github_organization_project

SERVICE = "projects.services.github_project"
ORG_NODE_ID = "O_kgDOBxxxxxx"
CREATED_PROJECT = {"id": "PVT_kwDONew", "title": "x", "url": "https://github.com/orgs/myorg/projects/42", "number": 42}


@patch(f"{SERVICE}.get_organization_id", return_value=ORG_NODE_ID)
class ProjectGithubProjectEndpointTestCase(TestCase):
    fixtures = DEFAULT_FIXTURES

    def setUp(self):
        created = setup_basic_project()
        self.organization = created["KippoOrganization"]
        self.project = created["KippoProject"]
        self.project.github_project_html_url = ""
        self.project.github_project_api_nodeid = ""
        self.project.save()
        self.client = APIClient()
        self.user = created["KippoUser"]
        self.client.force_authenticate(user=self.user)
        self.url = f"{settings.URL_PREFIX}/api/projects/{self.project.id}/github-project/"

    @patch(f"{SERVICE}.create_project_v2", return_value=CREATED_PROJECT)
    def test_org_member_creates_blank_project(self, mock_create: MagicMock, mock_org_id: MagicMock):
        response = self.client.post(self.url)
        self.assertEqual(response.status_code, HTTPStatus.CREATED, response.content)
        self.assertEqual(
            response.json(),
            {"github_project_html_url": CREATED_PROJECT["url"], "github_project_api_nodeid": CREATED_PROJECT["id"], "created_from_template": False},
        )
        mock_create.assert_called_once_with(ORG_NODE_ID, self.project.name, "kdakkfj")
        self.project.refresh_from_db()
        self.assertEqual(self.project.github_project_html_url, CREATED_PROJECT["url"])
        self.assertEqual(self.project.github_project_api_nodeid, CREATED_PROJECT["id"])

    @patch(f"{SERVICE}.copy_project_v2", return_value=CREATED_PROJECT)
    def test_copies_organization_template(self, mock_copy: MagicMock, mock_org_id: MagicMock):
        self.organization.default_github_project_template = "PVT_kwDOTemplate"
        self.organization.save()
        response = self.client.post(self.url)
        self.assertEqual(response.status_code, HTTPStatus.CREATED, response.content)
        self.assertTrue(response.json()["created_from_template"])
        mock_copy.assert_called_once_with("PVT_kwDOTemplate", ORG_NODE_ID, self.project.name, "kdakkfj")

    @patch(f"{SERVICE}.create_project_v2")
    def test_already_linked_returns_409(self, mock_create: MagicMock, mock_org_id: MagicMock):
        self.project.github_project_html_url = "https://github.com/orgs/myorg/projects/1"
        self.project.save()
        response = self.client.post(self.url)
        self.assertEqual(response.status_code, HTTPStatus.CONFLICT)
        self.assertEqual(response.json()["code"], "github_project_already_linked")
        mock_org_id.assert_not_called()
        mock_create.assert_not_called()

    def test_organization_without_token_returns_400(self, mock_org_id: MagicMock):
        self.organization.githubaccesstoken.delete()
        response = self.client.post(self.url)
        self.assertEqual(response.status_code, HTTPStatus.BAD_REQUEST)
        self.assertEqual(response.json()["code"], "github_not_configured")
        mock_org_id.assert_not_called()

    @patch(f"{SERVICE}.create_project_v2", side_effect=GithubGraphQLError("Permission denied PVT_secretnode"))
    def test_github_error_returns_502_generic_message_with_error_id(self, mock_create: MagicMock, mock_org_id: MagicMock):
        with self.assertLogs("projects.viewsets", level="ERROR") as logs:
            response = self.client.post(self.url)
        self.assertEqual(response.status_code, HTTPStatus.BAD_GATEWAY)
        body = response.json()
        self.assertEqual(body["code"], "github_api_error")
        self.assertEqual(body["detail"], "GitHub API request failed.")
        self.assertNotIn("PVT_secretnode", response.content.decode())
        # error_id locates the server log entry
        self.assertTrue(any(f"error_id={body['error_id']}" in line for line in logs.output))
        self.project.refresh_from_db()
        self.assertEqual(self.project.github_project_html_url, "")

    @patch("octocat.functions.run_graphql_request", return_value={"data": {"createProjectV2": None}, "errors": [{"message": "denied"}]})
    def test_rejected_mutation_returns_502(self, mock_graphql: MagicMock, mock_org_id: MagicMock):
        response = self.client.post(self.url)
        self.assertEqual(response.status_code, HTTPStatus.BAD_GATEWAY)
        self.assertEqual(response.json()["code"], "github_api_error")

    @patch("octocat.functions.requests.post", side_effect=requests.ConnectionError("dns failure"))
    def test_network_error_returns_502(self, mock_post: MagicMock, mock_org_id: MagicMock):
        response = self.client.post(self.url)
        self.assertEqual(response.status_code, HTTPStatus.BAD_GATEWAY)
        self.assertEqual(response.json()["code"], "github_api_error")

    @patch(f"{SERVICE}.create_project_v2", return_value=CREATED_PROJECT)
    def test_sets_updated_by_to_request_user(self, mock_create: MagicMock, mock_org_id: MagicMock):
        response = self.client.post(self.url)
        self.assertEqual(response.status_code, HTTPStatus.CREATED, response.content)
        self.project.refresh_from_db()
        self.assertEqual(self.project.updated_by, self.user)

    def test_non_member_gets_404(self, mock_org_id: MagicMock):
        github_manager = KippoUser.objects.get(username="github-manager")
        other_org = KippoOrganization.objects.create(
            name="other-org-ghproject", github_organization_name="otherorg-ghproject", created_by=github_manager, updated_by=github_manager
        )
        outsider = KippoUser.objects.create(username="ghproject-outsider", email="ghproject-outsider@example.com")
        OrganizationMembership.objects.create(user=outsider, organization=other_org, created_by=github_manager, updated_by=github_manager)
        client = APIClient()
        client.force_authenticate(user=outsider)
        response = client.post(self.url)
        self.assertEqual(response.status_code, HTTPStatus.NOT_FOUND)
        mock_org_id.assert_not_called()

    def test_unauthenticated_returns_401(self, mock_org_id: MagicMock):
        response = APIClient().post(self.url)
        self.assertEqual(response.status_code, HTTPStatus.UNAUTHORIZED)
        mock_org_id.assert_not_called()


@patch(f"{SERVICE}.get_organization_id", return_value=ORG_NODE_ID)
class CreateGithubOrganizationProjectServiceTestCase(TestCase):
    fixtures = DEFAULT_FIXTURES

    def setUp(self):
        created = setup_basic_project()
        self.user = created["KippoUser"]
        self.project = created["KippoProject"]
        self.project.github_project_html_url = ""
        self.project.github_project_api_nodeid = ""
        self.project.save()

    @patch(f"{SERVICE}.create_project_v2")
    def test_stale_instance_already_linked_in_db_raises(self, mock_create: MagicMock, mock_org_id: MagicMock):
        """The check reads the locked DB row, not the caller's instance (a concurrent call already linked it)."""
        stale = KippoProject.objects.get(pk=self.project.pk)
        KippoProject.objects.filter(pk=self.project.pk).update(github_project_html_url="https://github.com/orgs/myorg/projects/7")
        with self.assertRaises(GithubProjectAlreadyLinkedError):
            create_github_organization_project(stale, self.user)
        mock_org_id.assert_not_called()
        mock_create.assert_not_called()

    def test_concurrent_edit_to_other_fields_is_kept(self, mock_org_id: MagicMock):
        """Only the link fields are written: an edit landing during the GitHub call is not overwritten."""

        def edit_during_github_call(*_args: object) -> dict:
            KippoProject.objects.filter(pk=self.project.pk).update(name="renamed-during-call")
            return CREATED_PROJECT

        with patch(f"{SERVICE}.create_project_v2", side_effect=edit_during_github_call):
            result = create_github_organization_project(self.project, self.user)
        self.project.refresh_from_db()
        self.assertEqual(self.project.name, "renamed-during-call")
        self.assertEqual(self.project.github_project_html_url, result.url)
        self.assertEqual(self.project.updated_by, self.user)
