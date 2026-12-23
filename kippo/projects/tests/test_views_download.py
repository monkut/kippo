import urllib.parse
from http import HTTPStatus
from uuid import uuid4

from accounts.models import KippoOrganization, KippoUser, OrganizationMembership
from commons.tests import DEFAULT_FIXTURES, setup_basic_project
from commons.tests.utils import reset_buckets
from django.conf import settings
from django.contrib.admin.helpers import ACTION_CHECKBOX_NAME
from django.test import Client, TestCase
from django.urls import reverse

from kippo.awsclients import get_s3_client, s3_key_exists
from projects.functions import (
    generate_projectstatuscomments_csv,
    generate_projectweeklyeffort_csv,
    previous_week_startdate,
    user_download_key,
)
from projects.models import (
    KippoProject,
    KippoProjectStatus,
    KippoProjectUserMonthlyStatisfactionResult,
    KippoProjectUserStatisfactionResult,
    ProjectWeeklyEffort,
)


class DownloadViewTestCase(TestCase):
    fixtures = DEFAULT_FIXTURES

    def setUp(self):
        reset_buckets()
        created = setup_basic_project()
        self.organization = created["KippoOrganization"]
        self.project = created["KippoProject"]
        self.user = created["KippoUser"]
        self.github_manager = KippoUser.objects.get(username="github-manager")
        self.other_organization = KippoOrganization.objects.create(
            name="other-test-organization",
            github_organization_name="isstaffmodeladmintestcasebase-other-testorg",
            created_by=self.github_manager,
            updated_by=self.github_manager,
        )
        # add membership
        membership = OrganizationMembership(
            user=self.user,
            organization=self.other_organization,
            created_by=self.github_manager,
            updated_by=self.github_manager,
            is_developer=True,
        )
        membership.save()
        self.nonmember_organization = KippoOrganization.objects.create(
            name="nonmember-test-organization",
            github_organization_name="isstaffmodeladmintestcasebase-nonmember-testorg",
            created_by=self.github_manager,
            updated_by=self.github_manager,
        )

        self.no_org_user = KippoUser(
            username="noorguser",
            github_login="noorguser",
            password="test",  # noqa: S106
            email="noorguser@github.com",
            is_staff=True,
        )
        self.no_org_user.save()

        self.client = Client()
        # create ProjectWeeklyEffort
        ProjectWeeklyEffort.objects.create(project=self.project, week_start=previous_week_startdate(), user=self.user, hours=5)

        # create KippoProjectStatus
        KippoProjectStatus.objects.create(project=self.project, created_by=self.user, updated_by=self.user, comment="this is a comment")

    def test_data_download_waiter__generate_projectweeklyeffort_csv(self):
        key = user_download_key(str(self.organization.pk), str(self.user.pk), f"{uuid4()}.csv")
        ids = list(ProjectWeeklyEffort.objects.all().values_list("id", flat=True))
        generate_projectweeklyeffort_csv(user_id=str(self.user.id), key=key, effort_ids=ids)
        assert s3_key_exists(settings.DUMPDATA_S3_BUCKETNAME, key=key)

        urlencoded_key = urllib.parse.quote_plus(key)
        url = f"/projects/download/?filename={urlencoded_key}"
        self.client.force_login(self.user)

        response = self.client.get(url)
        self.assertEqual(response.status_code, HTTPStatus.OK)

        # update request referer to /projects/download/
        # - force redirect
        client = Client(HTTP_REFERER="/projects/download/")
        client.force_login(self.user)
        response = client.get(url, follow=True)
        expected = f"/projects/download/done/?filename={urlencoded_key}"
        self.assertRedirects(response, expected_url=expected)

        # update request referer to /projects/download/done/
        # - force redirect
        client = Client(HTTP_REFERER="/projects/download/done/")
        client.force_login(self.user)
        url = f"/projects/download/done/?filename={urlencoded_key}"
        response = client.get(url, follow=True)
        # django client redirects to root url, causing 404
        self.assertEqual(response.status_code, HTTPStatus.NOT_FOUND)
        # redirect_url = response.redirect_chain[-1][0]
        # response = requests.get(redirect_url)
        # self.assertEqual(response.status_code, HTTPStatus.OK)

    def test_data_download_waiter__generate_projectstatuscomments_csv(self):
        key = user_download_key(str(self.organization.pk), str(self.user.pk), f"{uuid4()}.csv")

        generate_projectstatuscomments_csv(project_ids=[str(self.project.id)], key=key)
        assert s3_key_exists(settings.DUMPDATA_S3_BUCKETNAME, key=key)

        urlencoded_key = urllib.parse.quote_plus(key)
        url = f"/projects/download/?filename={urlencoded_key}"
        self.client.force_login(self.user)

        response = self.client.get(url)
        self.assertEqual(response.status_code, HTTPStatus.OK)

        # update request referer to /projects/download/
        # - force redirect
        client = Client(HTTP_REFERER="/projects/download/")
        client.force_login(self.user)
        response = client.get(url, follow=True)
        expected = f"/projects/download/done/?filename={urlencoded_key}"
        self.assertRedirects(response, expected_url=expected)

        # update request referer to /projects/download/done/
        # - force redirect
        client = Client(HTTP_REFERER="/projects/download/done/")
        client.force_login(self.user)
        url = f"/projects/download/done/?filename={urlencoded_key}"
        response = client.get(url, follow=True)
        # django client redirects to root url, causing 404
        self.assertEqual(response.status_code, HTTPStatus.NOT_FOUND)

    def test_download_pages_reject_unsafe_back_path(self):
        self.client.force_login(self.user)
        default_back_path = f"{settings.URL_PREFIX}/admin/projects/projectweeklyeffort/"
        unsafe_back_paths = ("javascript:alert(1)", "https://evil.example.com/", "//evil.example.com/")
        for path in ("/projects/download/", "/projects/download/done/"):
            for back_path in unsafe_back_paths:
                with self.subTest(path=path, back_path=back_path):
                    response = self.client.get(path, {"filename": "tmp/download/missing.csv", "back_path": back_path})
                    self.assertEqual(response.status_code, HTTPStatus.OK)
                    self.assertEqual(response.context["back_path"], default_back_path)

    def test_download_pages_keep_same_host_back_path(self):
        self.client.force_login(self.user)
        back_path = f"{settings.URL_PREFIX}/admin/projects/kippoproject/"
        for path in ("/projects/download/", "/projects/download/done/"):
            with self.subTest(path=path):
                response = self.client.get(path, {"filename": "tmp/download/missing.csv", "back_path": back_path})
                self.assertEqual(response.context["back_path"], back_path)

    def test_download_pages_refuse_keys_outside_own_prefix(self):
        own_key = user_download_key(str(self.organization.pk), str(self.user.pk), f"{uuid4()}.csv")
        other_user_key = user_download_key(str(self.organization.pk), str(self.no_org_user.pk), f"{uuid4()}.csv")
        # the user's own pk under an organization they are not a member of (for example after leaving it)
        nonmember_organization_key = user_download_key(str(self.nonmember_organization.pk), str(self.user.pk), f"{uuid4()}.csv")
        dump_key = f"{settings.DUMPDATA_S3_KEY_PREFIX}all_20261218_000000.json.gz"
        for key in (own_key, other_user_key, nonmember_organization_key, dump_key):
            generate_projectstatuscomments_csv(project_ids=[str(self.project.id)], key=key)
            assert s3_key_exists(settings.DUMPDATA_S3_BUCKETNAME, key=key)

        for path in ("/projects/download/", "/projects/download/done/"):
            client = Client(HTTP_REFERER=path)
            client.force_login(self.user)
            for key in (other_user_key, nonmember_organization_key, dump_key):
                with self.subTest(path=path, key=key):
                    response = client.get(path, {"filename": key})
                    # refused keys render the page (200) instead of redirecting to the presigned URL
                    self.assertEqual(response.status_code, HTTPStatus.OK)
            with self.subTest(path=path, key=own_key):
                response = client.get(path, {"filename": own_key})
                self.assertEqual(response.status_code, HTTPStatus.FOUND)

    def _create_export_rows(self, project: KippoProject) -> dict[str, list[tuple]]:
        """One row per CSV export of `project`: {changelist url name: [(action, selected pk)]}."""
        effort, _ = ProjectWeeklyEffort.objects.get_or_create(
            project=project, week_start=previous_week_startdate(), user=self.user, defaults={"hours": 5}
        )
        scores = {"project": project, "fullfillment_score": 3, "growth_score": 3, "created_by": self.user, "updated_by": self.user}
        survey = KippoProjectUserStatisfactionResult.objects.create(**scores)
        monthly_survey = KippoProjectUserMonthlyStatisfactionResult.objects.create(date=previous_week_startdate(), **scores)
        return {
            "projectweeklyeffort": [("download_csv", effort.pk), ("download_monthly_csv", effort.pk)],
            "kippoproject": [("export_kippoprojectstatus_comments_csv", project.pk)],
            "kippoprojectuserstatisfactionresult": [("download_csv", survey.pk)],
            "kippoprojectusermonthlystatisfactionresult": [("download_csv", monthly_survey.pk)],
        }

    def test_admin_exports_are_written_under_the_selected_organization(self):
        other_project = KippoProject.objects.create(
            organization=self.other_organization,
            name="other-organization-project",
            columnset=self.project.columnset,
            created_by=self.github_manager,
            updated_by=self.github_manager,
        )
        own_rows = self._create_export_rows(self.project)
        other_rows = self._create_export_rows(other_project)
        self.client.force_login(self.user)  # member of both organizations

        for model_name, actions in own_rows.items():
            url = reverse(f"admin:projects_{model_name}_changelist")
            for (action, own_pk), (_, other_pk) in zip(actions, other_rows[model_name], strict=True):
                for organization, pk in ((self.organization, own_pk), (self.other_organization, other_pk)):
                    with self.subTest(model=model_name, action=action, organization=organization.name):
                        response = self.client.post(url, {"action": action, ACTION_CHECKBOX_NAME: [pk]})
                        self.assertEqual(response.status_code, HTTPStatus.FOUND)
                        key = urllib.parse.parse_qs(urllib.parse.urlparse(response.url).query)["filename"][0]
                        self.assertTrue(key.startswith(user_download_key(str(organization.pk), str(self.user.pk), "")), key)
                        content = get_s3_client().get_object(Bucket=settings.DUMPDATA_S3_BUCKETNAME, Key=key)["Body"].read().decode()
                        exported_project, absent_project = (
                            (self.project, other_project) if organization == self.organization else (other_project, self.project)
                        )
                        self.assertNotIn(absent_project.name, content)
                        if model_name != "kippoproject":  # other_project has no status comment
                            self.assertIn(exported_project.name, content)

                with self.subTest(model=model_name, action=action, organization="both"):
                    response = self.client.post(url, {"action": action, ACTION_CHECKBOX_NAME: [own_pk, other_pk]}, follow=True)
                    self.assertContains(response, "Select rows of one organization")
                    self.assertNotContains(response, "/projects/download/?filename")
