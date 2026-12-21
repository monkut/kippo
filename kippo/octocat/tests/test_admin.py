import json
from http import HTTPStatus
from pathlib import Path

from accounts.models import KippoUser, OrganizationMembership
from commons.admin import KippoAdminSite
from commons.tests import DEFAULT_FIXTURES, IsStaffModelAdminTestCaseBase, default_project_category, setup_basic_project
from django.contrib.admin.helpers import ACTION_CHECKBOX_NAME
from django.db.models import Q
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone
from projects.models import KippoMilestone, KippoProject, ProjectColumnSet
from tasks.models import KippoTask, KippoTaskStatus

from ..admin import GithubMilestoneAdmin, GithubRepositoryAdmin, GithubRepositoryLabelSetAdmin, GithubWebhookEventAdmin
from ..models import GithubMilestone, GithubRepository, GithubRepositoryLabelSet, GithubWebhookEvent
from .utils import load_webhookevent

DEFAULT_COLUMNSET_PK = "414e69c8-8ea3-4c9c-8129-6f5aac108fa2"
TESTDATA_DIRECTORY = Path(__file__).parent / "testdata"


class IsStaffOrganizationAdminTestCase(IsStaffModelAdminTestCaseBase):
    def setUp(self):
        super().setUp()
        self.current_date = timezone.now().date()
        default_columnset = ProjectColumnSet.objects.get(pk=DEFAULT_COLUMNSET_PK)
        # add GithubRepositories
        self.repository = GithubRepository.objects.create(
            organization=self.organization,
            name="myrepo",
            api_url="https://api.github.com/1",
            html_url="https://github.com/1",
            created_by=self.github_manager,
            updated_by=self.github_manager,
        )
        self.other_repository = GithubRepository.objects.create(
            organization=self.other_organization,
            name="myrepo2",
            api_url="https://api.github.com/2",
            html_url="https://github.com/2",
            created_by=self.github_manager,
            updated_by=self.github_manager,
        )

        # add GithubMilestones
        # -- create project for milestones
        # -- create kippomilestones
        # create projects from 2 orgs
        self.project1 = KippoProject.objects.create(
            organization=self.organization,
            name="project1",
            category=default_project_category(),
            columnset=default_columnset,
            start_date=self.current_date,
            created_by=self.github_manager,
            updated_by=self.github_manager,
        )
        self.milestone1 = KippoMilestone.objects.create(
            project=self.project1, title="milestone1", created_by=self.github_manager, updated_by=self.github_manager
        )

        self.project2 = KippoProject.objects.create(
            organization=self.other_organization,
            name="project2",
            category=default_project_category(),
            columnset=default_columnset,
            start_date=self.current_date,
            created_by=self.github_manager,
            updated_by=self.github_manager,
        )
        self.milestone2 = KippoMilestone.objects.create(
            project=self.project2, title="milestone2", created_by=self.github_manager, updated_by=self.github_manager
        )

        self.ghmilestone = GithubMilestone.objects.create(
            milestone=self.milestone1,
            repository=self.repository,
            number=123,
            api_url="https://api.github.com/milestone/1",
            html_url="https://github.com/milestone/1",
            created_by=self.github_manager,
            updated_by=self.github_manager,
        )
        self.other_ghmilestone = GithubMilestone.objects.create(
            milestone=self.milestone2,
            repository=self.other_repository,
            number=321,
            api_url="https://api.github.com/milestone/3",
            html_url="https://github.com/milestone/3",
            created_by=self.github_manager,
            updated_by=self.github_manager,
        )

        # add GithubLabelsets
        self.githublabelset = GithubRepositoryLabelSet.objects.create(
            organization=self.organization,
            name="mytestlabelset",
            labels=[{"name": "category:X", "description": "", "color": "AED6F1"}],
        )
        self.other_githublabelset = GithubRepositoryLabelSet.objects.create(
            organization=self.other_organization,
            name="othertestlabelset",
            labels=[{"name": "category:X", "description": "", "color": "AED6F1"}],
        )

    def test_githubrepositoryadmin_list_objects(self):
        modeladmin = GithubRepositoryAdmin(GithubRepository, self.site)
        qs = modeladmin.get_queryset(self.super_user_request)

        # should list all
        all_count = GithubRepository.objects.count()
        self.assertTrue(all_count == len(qs))

        # with staff user only single user with same org should be returned
        qs = modeladmin.get_queryset(self.staff_user_request)
        queryset = list(qs)
        expected_count = GithubRepository.objects.filter(organization__in=self.staff_user_request.user.organizations).count()
        self.assertTrue(
            len(queryset) == expected_count,
            f"actual({len(queryset)}) != expected({expected_count}): {', '.join(r.name for r in queryset)}",
        )

    def test_githubmilestoneadmin_list_objects(self):
        modeladmin = GithubMilestoneAdmin(GithubMilestone, self.site)
        qs = modeladmin.get_queryset(self.super_user_request)

        # should list all
        all_count = GithubMilestone.objects.count()
        self.assertTrue(all_count == len(qs))

        # with staff user only single user with same org should be returned
        qs = modeladmin.get_queryset(self.staff_user_request)
        queryset = list(qs)
        expected_count = GithubMilestone.objects.filter(repository__organization__in=self.staff_user_request.user.organizations).count()
        self.assertTrue(
            len(queryset) == expected_count,
            f"actual({len(queryset)}) != expected({expected_count}): {', '.join(str(m.number) for m in queryset)}",
        )

    def test_githublabelsetadmin_list_objects(self):
        modeladmin = GithubRepositoryLabelSetAdmin(GithubRepositoryLabelSet, self.site)
        qs = modeladmin.get_queryset(self.super_user_request)

        # should list all
        all_count = GithubRepositoryLabelSet.objects.count()
        self.assertTrue(all_count == len(qs))

        # with staff user only single user with same org should be returned
        qs = modeladmin.get_queryset(self.staff_user_request)
        queryset = list(qs)
        expected_count = GithubRepositoryLabelSet.objects.filter(
            Q(organization__in=self.staff_user_request.user.organizations) | Q(organization__isnull=True)
        ).count()
        self.assertTrue(
            len(queryset) == expected_count,
            f"actual({len(queryset)}) != expected({expected_count}): {', '.join(r.name for r in queryset)}",
        )

    def test_githubrepositoryadmin_form_foreignkeys_scoped(self):
        modeladmin = GithubRepositoryAdmin(GithubRepository, self.site)
        form_class = modeladmin.get_form(self.staff_user_request)
        fields = form_class.base_fields
        self.assertEqual(set(fields["organization"].queryset), {self.organization})
        self.assertIn(self.project1, fields["project"].queryset)
        self.assertNotIn(self.project2, fields["project"].queryset)
        label_sets = set(fields["label_set"].queryset)
        self.assertIn(self.githublabelset, label_sets)
        self.assertNotIn(self.other_githublabelset, label_sets)
        self.assertTrue(set(GithubRepositoryLabelSet.objects.filter(organization__isnull=True)) <= label_sets)

        # a forged POST with the other organization's rows is rejected
        data = {
            "organization": self.other_organization.pk,
            "project": self.project2.pk,
            "label_set": self.other_githublabelset.pk,
            "name": "forged",
            "api_url": "https://api.github.com/forged",
            "html_url": "https://github.com/forged",
        }
        form = form_class(data=data)
        self.assertFalse(form.is_valid())
        self.assertEqual(set(form.errors), {"organization", "project", "label_set"})

        # superusers keep every organization's choices
        superuser_form = modeladmin.get_form(self.super_user_request)(data=data)
        self.assertTrue(superuser_form.is_valid(), superuser_form.errors)

    def test_githubmilestoneadmin_form_foreignkeys_scoped(self):
        modeladmin = GithubMilestoneAdmin(GithubMilestone, self.site)
        form_class = modeladmin.get_form(self.staff_user_request)
        fields = form_class.base_fields
        self.assertEqual(set(fields["milestone"].queryset), {self.milestone1})
        self.assertEqual(set(fields["repository"].queryset), {self.repository})

        form = form_class(data={"milestone": self.milestone2.pk, "repository": self.other_repository.pk})
        self.assertFalse(form.is_valid())
        self.assertEqual(set(form.errors), {"milestone", "repository"})

        superuser_fields = modeladmin.get_form(self.super_user_request).base_fields
        self.assertIn(self.milestone2, superuser_fields["milestone"].queryset)
        self.assertIn(self.other_repository, superuser_fields["repository"].queryset)

    def test_githubwebhookeventadmin_list_objects(self):
        event = GithubWebhookEvent.objects.create(organization=self.organization, state="unprocessed", event_type="issues", event={})
        other_event = GithubWebhookEvent.objects.create(organization=self.other_organization, state="unprocessed", event_type="issues", event={})
        modeladmin = GithubWebhookEventAdmin(GithubWebhookEvent, self.site)

        superuser_ids = set(modeladmin.get_queryset(self.super_user_request).values_list("id", flat=True))
        self.assertEqual(superuser_ids, {event.id, other_event.id})

        staff_ids = set(modeladmin.get_queryset(self.staff_user_request).values_list("id", flat=True))
        self.assertEqual(staff_ids, {event.id})


class MockRequest:
    pass


class GithubWebhookEventAdminActionsTestCase(TestCase):
    fixtures = DEFAULT_FIXTURES

    def setUp(self):
        self.site = KippoAdminSite()
        # create superuser and related request mock
        self.superuser_username = "superuser_no_org"
        self.superuser_no_org = KippoUser.objects.create(username=self.superuser_username, is_superuser=True, is_staff=True)
        self.super_user_request = MockRequest()
        self.super_user_request.user = self.superuser_no_org

        self.repository_name = "myrepo"
        results = setup_basic_project(repository_name=self.repository_name)

        self.organization = results["KippoOrganization"]
        self.secret_encoded = self.organization.github_webhook_secret.encode("utf8")
        self.project = results["KippoProject"]
        self.user1 = results["KippoUser"]
        self.github_manager = KippoUser.objects.get(username="github-manager")

        # create user2 for task assignement check
        self.user2 = KippoUser(username="octocat2", github_login="octocat2", password="test", email="octocat2@github.com", is_staff=True)  # noqa: S106
        self.user2.save()

        orgmembership = OrganizationMembership(
            user=self.user2,
            organization=self.organization,
            is_developer=True,
            created_by=self.user2,
            updated_by=self.user2,
        )
        orgmembership.save()
        self.current_date = timezone.now().date()

        # remove existing task/taskstatus
        KippoTaskStatus.objects.all().delete()
        KippoTask.objects.all().delete()

        event_type = "issues"
        event_filepath = TESTDATA_DIRECTORY / "issues_webhook_existing.json"
        event_encoded, _ = load_webhookevent(event_filepath, secret_encoded=self.secret_encoded)
        event = json.loads(event_encoded.decode("utf8"))
        webhookevent = GithubWebhookEvent(organization=self.organization, state="unprocessed", event_type=event_type, event=event)
        webhookevent.save()

        self.client = Client()
        self.client.force_login(self.superuser_no_org)

        # create existing task
        existing_task = KippoTask(
            title="kippo task title",
            project=self.project,
            assignee=self.user1,
            description="body",
            github_issue_api_url=f"https://api.github.com/repos/{self.organization.github_organization_name}/{self.repository_name}/issues/9",
            github_issue_html_url=f"https://github.com/{self.organization.github_organization_name}/{self.repository_name}/issues/9",
            created_by=self.github_manager,
            updated_by=self.github_manager,
        )
        existing_task.save()

        # create existing taskstatus
        existing_taskstatus = KippoTaskStatus(
            task=existing_task,
            state="open",
            effort_date=self.current_date,
            estimate_days=3,
            created_by=self.github_manager,
            updated_by=self.github_manager,
        )
        existing_taskstatus.save()

    def test_process_webhook_events_action(self):
        modeladmin = GithubWebhookEventAdmin(GithubWebhookEvent, self.site)
        qs = modeladmin.get_queryset(self.super_user_request)

        data = {"action": "process_webhook_events", ACTION_CHECKBOX_NAME: [str(m.pk) for m in qs]}
        app_name = "octocat"
        model_name = "githubwebhookevent"
        change_url = reverse(f"admin:{app_name}_{model_name}_changelist")
        response = self.client.post(change_url, data, follow=True)
        assert response.status_code == HTTPStatus.OK, response.status_code

        actual = GithubWebhookEvent.objects.filter(state="processed").count()
        expected = GithubWebhookEvent.objects.all().count()
        self.assertTrue(actual == expected, f"actual({actual}) != expected({expected})")

    def test_reset_webhook_events_action(self):
        # set state to error
        GithubWebhookEvent.objects.all().update(state="error")
        assert GithubWebhookEvent.objects.all().count() == GithubWebhookEvent.objects.filter(state="error").count()

        modeladmin = GithubWebhookEventAdmin(GithubWebhookEvent, self.site)
        qs = modeladmin.get_queryset(self.super_user_request)

        data = {"action": "reset_webhook_events", ACTION_CHECKBOX_NAME: [str(m.pk) for m in qs]}
        app_name = "octocat"
        model_name = "githubwebhookevent"
        change_url = reverse(f"admin:{app_name}_{model_name}_changelist")
        response = self.client.post(change_url, data, follow=True)
        assert response.status_code == HTTPStatus.OK, response.status_code

        actual = GithubWebhookEvent.objects.filter(state="unprocessed").count()
        expected = GithubWebhookEvent.objects.all().count()
        self.assertTrue(actual == expected, f"actual({actual}) != expected({expected})")

    def test_get_pprint_event_escapes_html(self):
        payload = "</pre><script>alert(1)</script>"
        webhookevent = GithubWebhookEvent.objects.create(
            organization=self.organization, state="unprocessed", event_type="issues", event={"issue": {"body": payload}}
        )
        modeladmin = GithubWebhookEventAdmin(GithubWebhookEvent, self.site)
        result = str(modeladmin.get_pprint_event(webhookevent))
        self.assertTrue(result.startswith("<pre>"))
        self.assertNotIn("<script>", result)
        self.assertIn("&lt;script&gt;", result)
