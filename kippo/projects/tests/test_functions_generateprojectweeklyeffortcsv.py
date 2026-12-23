from accounts.models import KippoOrganization, KippoUser, OrganizationMembership, PersonalHoliday
from commons.tests import DEFAULT_FIXTURES, setup_basic_project
from commons.tests.utils import reset_buckets
from django.conf import settings
from django.test import Client, TestCase, override_settings
from django.utils import timezone

from kippo.awsclients import download_s3_csv, s3_key_exists
from projects.functions import generate_projectweeklyeffort_csv, previous_week_startdate
from projects.models import ProjectWeeklyEffort


class GenerateProjectWeeklyEffortCsvTestCase(TestCase):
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
        self.previous_week_date = previous_week_startdate()
        older = self.previous_week_date - timezone.timedelta(days=7)
        ProjectWeeklyEffort.objects.create(project=self.project, week_start=self.previous_week_date, user=self.user, hours=5)
        ProjectWeeklyEffort.objects.create(project=self.project, week_start=older, user=self.user, hours=5)

    def test_generate_projectweeklyeffort_csv(self):
        key = "tmp/test/test.csv"
        ids = list(ProjectWeeklyEffort.objects.all().values_list("id", flat=True))
        generate_projectweeklyeffort_csv(user_id=str(self.user.id), key=key, effort_ids=ids)

        self.assertTrue(s3_key_exists(bucket=settings.DUMPDATA_S3_BUCKETNAME, key=key))

        rows = download_s3_csv(bucket=settings.DUMPDATA_S3_BUCKETNAME, key=key)
        expected = 2
        self.assertEqual(len(rows), expected)

        key = "tmp/test/other.csv"
        from_datetime = self.previous_week_date
        generate_projectweeklyeffort_csv(user_id=str(self.user.id), key=key, effort_ids=ids, from_datetime_isoformat=from_datetime.isoformat())
        self.assertTrue(s3_key_exists(bucket=settings.DUMPDATA_S3_BUCKETNAME, key=key))

        rows = download_s3_csv(bucket=settings.DUMPDATA_S3_BUCKETNAME, key=key)
        expected = 1
        self.assertEqual(len(rows), expected, rows)

    def _export_holiday_users(self, from_datetime_isoformat: str | None = None) -> list[str]:
        """Export self.project's effort; return the user of every PersonalHoliday row."""
        key = "tmp/test/holidays.csv"
        ids = list(ProjectWeeklyEffort.objects.values_list("id", flat=True))
        generate_projectweeklyeffort_csv(user_id=str(self.user.id), key=key, effort_ids=ids, from_datetime_isoformat=from_datetime_isoformat)
        rows = download_s3_csv(bucket=settings.DUMPDATA_S3_BUCKETNAME, key=key)
        return sorted(row["user"] for row in rows if row["project"] == "PersonalHoliday")

    def _create_personal_holidays(self) -> KippoUser:
        """A holiday for a colleague (returned), self.user (member of two organizations) and two users outside the organization."""
        users = {}
        for username, organization in (("colleague", self.organization), ("outsider", self.other_organization)):
            users[username] = KippoUser.objects.create(username=username, github_login=username, first_name=username, last_name="test")
            OrganizationMembership.objects.create(
                user=users[username],
                organization=organization,
                created_by=self.github_manager,
                updated_by=self.github_manager,
                is_developer=True,
            )
        for user in (self.user, self.no_org_user, *users.values()):
            PersonalHoliday.objects.create(user=user, day=self.previous_week_date, created_by=user, updated_by=user)
        return users["colleague"]

    @override_settings(INCLUDE_PERSIONALHOLIDAYS_IN_WORKEFFORT_CSV=True)
    def test_personal_holidays_only_of_exported_organization_members(self):
        colleague = self._create_personal_holidays()
        expected = sorted([self.user.display_name, colleague.display_name])
        # self.user also belongs to other_organization: one row each, and none for that organization's other member
        self.assertEqual(self._export_holiday_users(), expected)
        # no effort left after the date filter: still the exported organization's members
        ProjectWeeklyEffort.objects.filter(week_start=self.previous_week_date).delete()
        self.assertEqual(self._export_holiday_users(self.previous_week_date.isoformat()), expected)

    def test_personal_holidays_excluded_by_default(self):
        self._create_personal_holidays()
        self.assertEqual(self._export_holiday_users(), [])
