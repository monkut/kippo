import datetime
import logging
import re
import secrets
import string
import uuid
import zoneinfo
from collections import Counter, defaultdict
from collections.abc import Collection, Generator, Iterable
from typing import TYPE_CHECKING, Any

from commons.definitions import SATURDAY, SUNDAY
from commons.functions import last_of_month, timezone_name_for_country, to_fullwidth_katakana
from commons.models import TimestampedModel, UserCreatedBaseModel
from django.conf import settings
from django.contrib.auth.models import AbstractUser
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator, validate_email
from django.db import models
from django.db.models import Q, QuerySet
from django.db.models.signals import pre_delete
from django.dispatch import receiver
from django.utils import timezone
from django.utils.text import slugify
from django.utils.translation import gettext_lazy as _

from accounts.definitions import AttendanceRecordCategory

if TYPE_CHECKING:
    from projects.models import ProjectColumnSet

logger = logging.getLogger(__name__)


JAPAN_FISCALYEAR_START_MONTH = 4
DEFAULT_ORGANIZATION_TIMEZONE = "Asia/Tokyo"  # JST


def generate_random_secret(n: int = 20) -> str:
    """Generate a random string of n length"""
    return "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(n))


def validate_timezone(value: str) -> None:
    """Validate that ``value`` is a known IANA timezone name (e.g. 'Asia/Tokyo')."""
    if value not in zoneinfo.available_timezones():
        raise ValidationError(_("%(value)s is not a valid IANA timezone name."), params={"value": value})


# full-width katakana ァ..ヺ, the middle dot ・, the long-vowel mark ー and the iteration marks ヽヾ
FULLWIDTH_KATAKANA_PATTERN = re.compile(r"[\u30A1-\u30FE]+")


def validate_katakana(value: str) -> None:
    """Validate that ``value`` is full-width katakana (run after to_fullwidth_katakana normalization)."""
    if not FULLWIDTH_KATAKANA_PATTERN.fullmatch(value):
        raise ValidationError(_("%(value)s is not full-width katakana."), params={"value": value})


def zoneinfo_or_none(timezone_name: str | None) -> zoneinfo.ZoneInfo | None:
    """The timezone called `timezone_name`, or None when the name is empty or unknown.

    validate_timezone only runs on full_clean (admin forms), not on .save(), so a bad or empty
    value can be persisted programmatically; callers fall back instead of raising on ZoneInfo().
    """
    if not timezone_name:
        return None
    try:
        return zoneinfo.ZoneInfo(timezone_name)
    except (zoneinfo.ZoneInfoNotFoundError, ValueError):
        return None


def resolve_timezone(user: "KippoUser | None", organization: "KippoOrganization | None") -> zoneinfo.ZoneInfo:
    """The timezone `user` works in within `organization`. Either may be None.

    In order: the user's own timezone (KippoUser.get_own_timezone); the organization's; JST.
    """
    own_timezone = user.get_own_timezone() if user else None
    if own_timezone:
        return own_timezone
    return organization.get_timezone() if organization else zoneinfo.ZoneInfo(DEFAULT_ORGANIZATION_TIMEZONE)


class KippoOrganization(UserCreatedBaseModel):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=256)
    github_organization_name = models.CharField(max_length=100, unique=True)
    day_workhours = models.PositiveSmallIntegerField(default=7, help_text=_("Defines the number of hours in the workday"))
    default_task_category = models.CharField(
        max_length=256,
        default=settings.DEFAULT_KIPPOTASK_CATEGORY,
        blank=True,
        help_text=_("Default category to apply to KippoTask objects"),
    )
    default_task_display_state = models.CharField(
        max_length=150, default="in-progress", help_text=_("Default Task STATE to show on initial task view")
    )
    default_labelset = models.ForeignKey(
        "octocat.GithubRepositoryLabelSet",
        on_delete=models.DO_NOTHING,
        null=True,
        default=None,
        blank=True,
        help_text=_("If defined newly identified GithubRepository will AUTOMATICALLY have this LabelSet assigned"),
    )
    default_holiday_country = models.ForeignKey(
        "accounts.Country",
        on_delete=models.DO_NOTHING,
        null=True,
        blank=True,
        help_text=_("Country that organization defaults to for holidays"),
    )
    default_github_project_template = models.CharField(
        max_length=255,
        blank=True,
        default="",
        help_text=_("GitHub ProjectsV2 node ID to use as template when creating projects"),
    )
    google_forms_project_survey_url = models.URLField(default="", blank=True, help_text=_('If a "Project Survey" is defined, include here'))
    google_forms_project_survey_projectid_entryid = models.CharField(
        max_length=255,
        default="",
        blank=True,
        help_text=_('"Project Identifier" field in survey (ex: "entry:123456789")'),
    )
    github_webhook_secret = models.CharField(max_length=20, default=generate_random_secret, editable=False, help_text=_("Github Webhook Secret"))
    weekly_project_time_deadline = models.TimeField(
        default=datetime.time(12, 5), help_text=_("Cutoff deadline defining the latest time status will be included in the weekly report")
    )
    weekly_effort_close_offset_days = models.PositiveSmallIntegerField(
        default=settings.DEFAULT_WEEKLYEFFORT_CLOSE_OFFSET_DAYS,
        validators=(MinValueValidator(7),),  # entry starts the week AFTER the target week; users get at least 1 week to enter
        help_text=_("週間稼働の締めまでの日数: 月内最終週の入力開始日 (最終月曜+7日) からこの日数の経過で当月分の編集を締める (kippo#33 / T17)"),
    )
    slack_api_token = models.CharField(
        max_length=60,
        blank=True,
        default="",
        help_text=_("REQUIRED if slack channel reporting is desired"),
    )
    slack_signing_secret = models.CharField(max_length=255, blank=True, default="", help_text=_("Slack signing secret for this organization"))
    slack_channel_name = models.CharField(
        max_length=60,
        blank=True,
        default="#kippo",
        help_text=_("REQUIRED if slack channel reporting is desired"),
    )
    slack_bot_name = models.CharField(
        max_length=60,
        blank=True,
        default="kippo",
        help_text=_("REQUIRED if slack channel reporting is desired"),
    )
    slack_bot_iconurl = models.URLField(blank=True, default="", help_text=_("URL link to slack bot display image"))
    slack_command_name = models.CharField(max_length=15, default="kippo", help_text=_("Slack command name to use"))
    slack_weekly_project_report_channel = models.CharField(
        max_length=50, blank=True, default="#kippo", help_text=_("Slack channel to post weekly project report")
    )
    slack_attendance_report_channel = models.CharField(
        max_length=50, blank=True, default="#kippo", help_text=_("Slack channel to post attendance report")
    )
    enable_slack_channel_reporting = models.BooleanField(
        default=False,
        help_text=_("Enable Slack channel reporting for this organization"),
    )
    calendar_email = models.EmailField(
        blank=True,
        default="",
        help_text=_(
            "Optional. Resource Calendar email (c_xxx@resource.calendar.google.com). "
            "When set, it is added as a forced attendee (the 'add' parameter) of project MTG "
            "calendar-template URLs so created meeting minutes are collected per-project."
        ),
    )
    listener_api_url = models.URLField(
        blank=True,
        default="",
        help_text=_(
            "Optional. kiconia-kippo-listener API base URL (Lambda Function URL). "
            "When set, the kippo-ui project-status view reports the displayed project to the listener "
            "so meeting notes are attributed to it."
        ),
    )
    listener_api_key = models.CharField(
        max_length=128,
        blank=True,
        default="",
        help_text=_("kiconia-kippo-listener API key (X-API-Key). Shared with the facilitators who run the listener."),
    )

    fiscalyear_start_month = models.PositiveSmallIntegerField(
        default=JAPAN_FISCALYEAR_START_MONTH, validators=[MaxValueValidator(12), MinValueValidator(1)]
    )
    timezone_name = models.CharField(
        _("タイムゾーン"),
        max_length=64,
        default=DEFAULT_ORGANIZATION_TIMEZONE,
        validators=[validate_timezone],
        help_text=_("IANA timezone used for fiscal-year / date determination (default: Asia/Tokyo / JST)."),
    )
    project_assignment_member_soft_ceiling = models.PositiveSmallIntegerField(
        default=settings.DEFAULT_PROJECT_ASSIGNMENT_MEMBER_SOFT_CEILING,
        validators=[MinValueValidator(1), MaxValueValidator(100)],
        help_text=_(
            "Target maximum total project utilization percentage per organization member. "
            "Drives the suggester's per-pattern percentage cap so proposed assignments leave "
            "headroom for non-project work. 1-100; the absolute hard cap remains 100%."
        ),
    )
    default_columnset = models.ForeignKey(
        "projects.ProjectColumnSet",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        default=None,
        related_name="+",
        help_text=_("Default ProjectColumnSet applied to new projects created for this organization"),
    )

    @property
    def email_domains(self) -> QuerySet:
        """Domains the organization has shown to own; others have no effect."""
        domains = EmailDomain.objects.filter(organization=self, verified_datetime__isnull=False)
        return domains

    @property
    def slug(self):
        return slugify(self.name, allow_unicode=True)

    def get_membership_kippousers(self) -> list["KippoUser"]:
        memberships = OrganizationMembership.objects.filter(organization=self).order_by("user__username").select_related("user")
        users = [m.user for m in memberships]
        return users

    def get_github_developer_kippousers(self) -> list["KippoUser"]:
        """Get KippoUser objects for users with a github login, membership to this organization, and is_developer=True status"""
        developer_memberships = OrganizationMembership.objects.filter(
            user__github_login__isnull=False, organization=self, is_developer=True
        ).select_related("user")
        developer_users = [m.user for m in developer_memberships]
        return developer_users

    @property
    def github_webhook_url(self) -> str:
        return f"{settings.URL_PREFIX}/octocat/webhook/{self.pk}/"

    @property
    def slack_webhook_url(self) -> str:
        return f"{settings.URL_PREFIX}/accounts/slack/webhook/{self.pk}/"

    def create_unassigned_kippouser(self):
        # AUTO-CREATE organization specific unassigned user
        cli_manager_user = get_climanager_user()
        unassigned_username = f"{settings.UNASSIGNED_USER_GITHUB_LOGIN_PREFIX}-{self.slug}"
        unassigned_github_login = unassigned_username
        logger.info(f"Creating ({unassigned_github_login}) user for: {self.name}")
        user = KippoUser(username=unassigned_username, github_login=unassigned_github_login, is_staff=False, is_superuser=False)
        user.save()

        membership = OrganizationMembership(user=user, organization=self, is_developer=True, created_by=cli_manager_user, updated_by=cli_manager_user)
        membership.save()

    def get_unassigned_kippouser(self):
        membership = OrganizationMembership.objects.get(organization=self, user__username__startswith=settings.UNASSIGNED_USER_GITHUB_LOGIN_PREFIX)
        return membership.user

    def get_default_columnset(self) -> "ProjectColumnSet | None":
        """Resolve the ProjectColumnSet to apply to new projects for this organization.

        Preference order: explicit `default_columnset` -> first org-specific columnset ->
        first global (organization-null) columnset. Returns None when none is available.
        """
        from projects.models import ProjectColumnSet

        if self.default_columnset_id:
            return self.default_columnset
        columnset = ProjectColumnSet.objects.filter(organization=self).first()
        if not columnset:
            columnset = ProjectColumnSet.objects.filter(organization__isnull=True).first()
        return columnset

    def clean(self):
        if self.google_forms_project_survey_url and not self.google_forms_project_survey_url.endswith("viewform"):
            raise ValidationError(f'Google Forms URL does not to end with expected "viewform": {self.google_forms_project_survey_url}')

        if self.enable_slack_channel_reporting and not all(
            (self.slack_api_token, self.slack_bot_name, self.slack_channel_name, self.slack_signing_secret)
        ):
            raise ValidationError(
                "'slack_api_token', 'slack_bot_name' and 'slack_channel_name' must be defined if 'enable_slack_channel_reporting' is True"
            )

    def save(self, *args, **kwargs):
        if self._state.adding:  # created (for when using UUIDField as id)
            super().save(*args, **kwargs)
            self.create_unassigned_kippouser()
        else:
            super().save(*args, **kwargs)

    def get_next_fiscal_year(self) -> timezone.datetime:
        current = timezone.localtime()
        while current.month != self.fiscalyear_start_month:
            current += timezone.timedelta(days=1)
        next_fiscal_year = current.replace(day=1)
        return next_fiscal_year

    def get_timezone(self) -> zoneinfo.ZoneInfo:
        """The organization's timezone (timezone_name; JST when the stored value is empty or invalid)."""
        return zoneinfo_or_none(self.timezone_name) or zoneinfo.ZoneInfo(DEFAULT_ORGANIZATION_TIMEZONE)

    def current_fiscal_year_start(self) -> datetime.date:
        """Start date of this organization's current fiscal year — (fiscalyear_start_month, day 1) in
        the most recent year on or before today, where 'today' is the current date in the
        organization's timezone (timezone_name; falls back to JST if the stored value is invalid).
        """
        today = timezone.localdate(timezone=self.get_timezone())
        year = today.year if today.month >= self.fiscalyear_start_month else today.year - 1
        return datetime.date(year, self.fiscalyear_start_month, 1)

    def get_weeklyeffort_close_datetime(self, week_start: datetime.date) -> datetime.datetime:
        """週間稼働の締め日時 (T17): 締めは月単位 — week_start が属する月の全エントリが同時に締まる。

        エントリの入力は対象週の翌週から始まるため、月内最終週 (最後の月曜開始) の入力開始日は
        「最終月曜 + 7日」。締め日はそこから組織の weekly_effort_close_offset_days 日後
        (最低7日 = 入力期間1週間を保証)、時刻は組織の weekly_project_time_deadline。
        """
        month_last_day = last_of_month(week_start)
        month_last_monday = month_last_day - datetime.timedelta(days=month_last_day.weekday())  # weekday(): Monday == 0
        month_last_entry_start = month_last_monday + datetime.timedelta(days=7)  # entry for the final week begins the following Monday
        close_date = month_last_entry_start + datetime.timedelta(days=self.weekly_effort_close_offset_days)
        return datetime.datetime.combine(close_date, self.weekly_project_time_deadline, tzinfo=settings.JST)

    def is_weeklyeffort_closed(self, user: "KippoUser", week_start: datetime.date, now: datetime.datetime | None = None) -> bool:
        """締め判定: 締め日時を過ぎていて、有効なアンロックが無ければ編集不可 (T17/T18)"""
        from projects.models import ProjectWeeklyEffortUnlock

        now = now or timezone.now()
        if now < self.get_weeklyeffort_close_datetime(week_start):
            return False
        return not ProjectWeeklyEffortUnlock.has_active_unlock(organization=self, user=user, week_start=week_start, now=now)

    def __str__(self) -> str:
        return f"{self.__class__.__name__}({self.name}-{self.github_organization_name})"


class EmailDomain(UserCreatedBaseModel):
    organization = models.ForeignKey(KippoOrganization, on_delete=models.CASCADE)
    domain = models.CharField(
        max_length=255,
        help_text=_("Organization email domains allowed to access organization information [USERNAME@{DOMAIN}]"),
    )
    is_staff_domain = models.BooleanField(default=True, help_text=_("Domain has access to admin"))
    verification_token = models.CharField(
        max_length=64,
        blank=True,
        default="",
        editable=False,
        help_text=_("Value of the DNS TXT record that shows that the organization owns the domain"),
    )
    # A domain added by a superuser counts as verified; organization admins add theirs through the API, unverified.
    verified_datetime = models.DateTimeField(
        null=True, blank=True, default=timezone.now, editable=False, help_text=_("Without a value, the domain has no effect")
    )

    def __str__(self) -> str:
        return f"{self.__class__.__name__}({self.domain})"

    def clean(self):
        email_address_with_domain = f"test@{self.domain}"
        try:
            validate_email(email_address_with_domain)  # will raise ValidationError on failure
        except ValidationError:
            raise ValidationError(f'"{self.domain}" is not a valid EMAIL DOMAIN!') from None


class OrganizationMembership(UserCreatedBaseModel):
    user = models.ForeignKey("KippoUser", on_delete=models.DO_NOTHING, verbose_name=_("ユーザー"))
    organization = models.ForeignKey("KippoOrganization", on_delete=models.DO_NOTHING, verbose_name=_("組織"))
    email = models.EmailField(blank=True, default="", verbose_name=_("メールアドレス"), help_text=_("Email address with Organization"))
    slack_username = models.CharField(max_length=100, blank=True, default="", verbose_name=_("Slackユーザー名"), help_text=_("Slack username"))
    slack_user_id = models.CharField(max_length=100, blank=True, default="", help_text=_("Slack user ID"))
    slack_image_url = models.URLField(blank=True, default="", help_text=_("Slack user image URL"))
    # TODO: add OPTIONAL -- contract_start, contract_end
    # in order to define the start/stop of when the user may work
    is_project_manager = models.BooleanField(default=False, verbose_name=_("プロジェクトマネージャー"))
    is_developer = models.BooleanField(default=True, verbose_name=_("開発者"))
    is_admin = models.BooleanField(
        default=False,
        verbose_name=_("組織管理者"),
        help_text=_("Organization admin: may invite members to this organization"),
    )
    is_intern = models.BooleanField(default=False, verbose_name=_("インターン"))
    is_assignable = models.BooleanField(
        default=True,
        verbose_name=_("割当対象"),
        help_text=_("Listed in the project-assignment UIs (月別プロジェクト割当, assignment picker)"),
    )
    # TODO: Update to allow for fractional days 1.0 - 0.0
    sunday = models.BooleanField(default=False, help_text=_("Works Sunday"))
    monday = models.BooleanField(default=True, help_text=_("Works Monday"))
    tuesday = models.BooleanField(default=True, help_text=_("Works Tuesday"))
    wednesday = models.BooleanField(default=True, help_text=_("Works Wednesday"))
    thursday = models.BooleanField(default=True, help_text=_("Works Thursday"))
    friday = models.BooleanField(default=True, help_text=_("Works Friday"))
    saturday = models.BooleanField(default=False, help_text=_("Works Saturday"))

    class Meta:
        ordering = ["user__username"]
        unique_together = (
            "user",
            "organization",
        )
        indexes = (models.Index(fields=["user_id", "organization_id"]),)
        verbose_name = _("組織メンバー")
        verbose_name_plural = _("組織メンバー")

    @property
    def committed_days(self) -> int:
        weekdays = ("sunday", "monday", "tuesday", "wednesday", "thursday", "friday", "saturday")
        result = sum(1 for day in weekdays if getattr(self, day))
        return result

    @property
    def max_available_weekly_hours(self) -> int:
        total_hours = self.committed_days * self.organization.day_workhours
        return total_hours

    @property
    def committed_weekdays(self) -> list[int]:
        """Return the integer weekday values for committed days"""
        workday_attrs = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
        weekdays = []
        for weekday, attr in enumerate(workday_attrs):  # 0 - start (monday)
            is_committed = getattr(self, attr)
            if is_committed:
                weekdays.append(weekday)
        return weekdays

    def get_workday_identifers(self) -> tuple[str]:
        """Convert membership workdays to string list used by qlu scheduler"""
        workday_attrs = ("sunday", "monday", "tuesday", "wednesday", "thursday", "friday", "saturday")
        identifiers = []
        for attr in workday_attrs:
            if getattr(self, attr):
                workday_id = attr.capitalize()[:3]  # 'sunday' -> 'Sun'
                identifiers.append(workday_id)
        return tuple(identifiers)

    @property
    def email_domain(self):
        domain = self.email.split("@")[-1]  # NAME@DOMAIN.COM -> [ 'NAME', 'DOMAIN.COM']
        return domain

    def clean(self, *args, **kwargs):
        super().clean(*args, **kwargs)

        # `organization` is unset when its own form field failed validation (missing, or a pk
        # outside the scoped choices). ModelForm._post_clean calls Model.clean() regardless of
        # the exclusion list, so dereferencing it here raises RelatedObjectDoesNotExist -- a 500
        # -- instead of letting the field error render. Nothing to check without an email either.
        if not self.email or not self.organization_id:
            return

        # check that given email matches expected organization email domain
        organization_domains = [d.domain for d in self.organization.email_domains]
        if self.email_domain in organization_domains:
            return
        # an address invited to the organization is a member regardless of its domain
        if OrganizationInvite.objects.filter(organization_id=self.organization_id, email=self.email, is_complete=True).exists():
            return
        raise ValidationError(f"Invalid email address ({self.email}) for organization({self.organization}) domains: {organization_domains}")

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)

        # update user with is_staff/is_active state based on the organization domain.is_staff_domain value
        logger.info(f"User({self.user}) added to {self.organization}!")

        is_staff = False
        for domain in self.organization.email_domains:
            if domain.is_staff_domain:
                is_staff = True
                break

        if is_staff and not self.user.is_api_readonly:
            logger.info(f"Updating User({self.user.username}) is_staff/is_active -> True")
            self.user.is_staff = True
            self.user.is_active = True
            # only these fields: a full save would write back a stale is_api_readonly
            self.user.save(update_fields=["is_staff", "is_active"])

    def __str__(self) -> str:
        return f"OrganizationMembership({self.organization}:{self.user.username})"


class KippoUser(AbstractUser):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    memberships = models.ManyToManyField(
        KippoOrganization,
        through="OrganizationMembership",
        through_fields=("user", "organization"),
        blank=True,
        default=None,
    )
    github_login = models.CharField(max_length=100, blank=True, default="", help_text="Github Login username")
    is_github_outside_collaborator = models.BooleanField(default=False, help_text=_("Set to True if User is an outside collaborator"))
    holiday_country = models.ForeignKey(
        "accounts.Country",
        on_delete=models.DO_NOTHING,
        null=True,
        blank=True,
        help_text=_("Country that user participates in holidays"),
    )
    timezone_name = models.CharField(
        max_length=64,
        blank=True,
        default="",
        validators=[validate_timezone],
        verbose_name=_("タイムゾーン"),
        help_text=_(
            "IANA timezone the user works in (e.g. Asia/Tokyo). Leave blank to use the holiday country's "
            "timezone (when the whole country keeps one time), otherwise the organization's."
        ),
    )
    # first_name / last_name (AbstractUser) hold the name in the person's own script: kanji/kana for Japanese staff, Latin for others
    last_name_kana = models.CharField(
        max_length=150,
        blank=True,
        default="",
        validators=[validate_katakana],
        verbose_name=_("セイ"),
        help_text=_("Surname reading in full-width katakana (e.g. タナカ). Hiragana / half-width kana are converted on save."),
    )
    first_name_kana = models.CharField(
        max_length=150,
        blank=True,
        default="",
        validators=[validate_katakana],
        verbose_name=_("メイ"),
        help_text=_("Given name reading in full-width katakana (e.g. カズヨシ). Hiragana / half-width kana are converted on save."),
    )
    last_name_latin = models.CharField(
        max_length=150, blank=True, default="", verbose_name=_("姓（ローマ字）"), help_text=_("Surname in Latin script (e.g. Tanaka).")
    )
    first_name_latin = models.CharField(
        max_length=150, blank=True, default="", verbose_name=_("名（ローマ字）"), help_text=_("Given name in Latin script (e.g. Kazuyoshi).")
    )

    is_api_readonly = models.BooleanField(
        default=False,
        verbose_name=_("API read-only"),
        help_text=_("Account for a program that only reads: the API refuses every change. Cannot be staff or superuser."),
    )

    KANA_NAME_FIELDS = ("last_name_kana", "first_name_kana")

    class Meta(AbstractUser.Meta):
        constraints = (
            models.CheckConstraint(
                condition=Q(is_api_readonly=False) | Q(is_staff=False, is_superuser=False),
                name="kippouser_api_readonly_not_staff",
                violation_error_message=_("An API read-only user cannot have staff or superuser status."),
            ),
        )

    def _normalize_kana_names(self) -> None:
        for field_name in self.KANA_NAME_FIELDS:
            setattr(self, field_name, to_fullwidth_katakana(getattr(self, field_name)))

    def clean_fields(self, exclude: Collection[str] | None = None) -> None:
        # normalize before the katakana validators run, so hiragana / half-width input is accepted
        self._normalize_kana_names()
        super().clean_fields(exclude=exclude)

    def save(self, *args, **kwargs):
        self._normalize_kana_names()
        super().save(*args, **kwargs)

    def refresh_from_db(self, using: str | None = None, fields: Iterable[str] | None = None, **kwargs) -> None:
        # a user built from a token (accounts/tokens.py) has deferred fields: load them all with one query, not one each
        if fields is not None:
            fields = set(fields)
            deferred_fields = self.get_deferred_fields()
            if fields & deferred_fields:
                fields |= deferred_fields
        super().refresh_from_db(using, fields, **kwargs)

    def get_own_timezone(self) -> zoneinfo.ZoneInfo | None:
        """The user's timezone_name, else the holiday country's timezone when the whole country keeps one time. None when neither."""
        own_timezone = zoneinfo_or_none(self.timezone_name)
        if own_timezone or not self.holiday_country_id:
            return own_timezone
        return zoneinfo_or_none(timezone_name_for_country(self.holiday_country.alpha_2))

    def get_timezone(self, organization: KippoOrganization | None = None) -> zoneinfo.ZoneInfo:
        """The timezone this user works in: their own (get_own_timezone), else `organization`'s, else JST."""
        return resolve_timezone(self, organization)

    @property
    def display_name(self):
        github_login_display = ""
        if self.github_login and self.github_login.startswith("unassigned"):
            github_login_display = " (unassigned)"
        elif self.github_login:
            github_login_display = f" ({self.github_login})"

        return f" {self.first_name} {self.last_name}{github_login_display}"

    def personal_holiday_dates(self) -> Generator[datetime.date]:
        for holiday in PersonalHoliday.objects.filter(user=self):
            holiday_start_date = holiday.day
            for days in range(holiday.duration):
                date = holiday_start_date + timezone.timedelta(days=days)
                yield date

    def get_holiday_country(self, organization: KippoOrganization | None = None) -> "Country | None":
        """The country whose public holidays apply: the user's own, else the default of `organization` (kippo#126).

        Without `organization`: the default of the user's first organization that has one.
        """
        if self.holiday_country_id:
            return self.holiday_country
        if organization:
            return organization.default_holiday_country
        organization = self.organizations.filter(default_holiday_country__isnull=False).select_related("default_holiday_country").first()
        return organization.default_holiday_country if organization else None

    def public_holiday_dates(self, organization: KippoOrganization | None = None) -> QuerySet:
        """Public holidays of the user's holiday country (see get_holiday_country)."""
        return PublicHoliday.objects.filter(country=self.get_holiday_country(organization)).values_list("day", flat=True)

    @property
    def organizations(self) -> QuerySet:
        # `unique_together = ("user", "organization")` on OrganizationMembership guarantees
        # each (user, organization) pair appears at most once, so the inner values_list is
        # already deduplicated — no `.distinct()` needed.
        # `.order_by("name")` makes the outer queryset deterministic so callers that index
        # `[0]` (e.g. set_user_session_organization in projects.views) get the same
        # "first" organization across separate SELECT invocations within a transaction.
        organization_ids = OrganizationMembership.objects.filter(user=self).values_list("organization", flat=True)
        return KippoOrganization.objects.filter(id__in=organization_ids).order_by("name")

    @property
    def admin_organizations(self) -> QuerySet:
        """Organizations for which this user holds the `OrganizationMembership.is_admin` role."""
        # Mirrors `organizations` above: the OrganizationMembership `unique_together`
        # guarantees the inner values_list is deduplicated, and `.order_by("name")` keeps
        # the outer queryset deterministic.
        organization_ids = OrganizationMembership.objects.filter(user=self, is_admin=True).values_list("organization", flat=True)
        return KippoOrganization.objects.filter(id__in=organization_ids).order_by("name")

    def is_organization_admin_of(self, organization: KippoOrganization) -> bool:
        """True if this user administers the given organization (superusers administer all)."""
        if self.is_superuser:
            return True
        return OrganizationMembership.objects.filter(user=self, organization=organization, is_admin=True).exists()

    def visible_users_filter(self) -> Q:
        """KippoUser filter for the users this user may see in pickers and lists (kiconiaworks/kippo#103).

        Inactive (`is_active=False`) users are visible only to superusers and to admins of an organization
        the inactive user belongs to. Joins memberships: apply `.distinct()` to the filtered queryset.
        """
        if self.is_superuser:
            return Q()
        return Q(is_active=True) | Q(organizationmembership__organization__in=self.admin_organizations)

    def get_membership(self, organization: KippoOrganization) -> OrganizationMembership:
        return OrganizationMembership.objects.get(user=self, organization=organization)

    def get_assigned_kippotasks(self) -> QuerySet:
        from tasks.models import KippoTask

        return KippoTask.objects.filter(is_closed=False, assignee=self)

    def get_estimatedays(self) -> float:
        tasks = self.get_assigned_kippotasks()
        total_estimatedays = 0
        for task in tasks:
            active_columnnames = task.project.get_active_column_names()
            lastest_taskstatus = task.latest_kippotaskstatus()
            if lastest_taskstatus.state in active_columnnames:
                total_estimatedays += lastest_taskstatus.estimate_days if lastest_taskstatus.estimate_days else 0
        return float(total_estimatedays)

    def __str__(self) -> str:
        display_name = f"{self.username}"
        if self.last_name and self.first_name:
            display_name = f"({self.last_name.capitalize()}, {self.first_name.capitalize()}) {self.username}"
        return display_name


class OrganizationInvite(UserCreatedBaseModel):
    organization = models.ForeignKey(KippoOrganization, on_delete=models.CASCADE, verbose_name=_("組織"))
    email = models.EmailField(db_index=True, verbose_name=_("メールアドレス"), help_text=_("Email address to send invite to"))
    expiration_date = models.DateField(editable=False, verbose_name=_("有効期限"), help_text=_("Date the invite expires"))
    is_complete = models.BooleanField(
        default=False,
        editable=False,
        verbose_name=_("処理済み"),
        help_text=_("True if the invite has been processed"),
    )
    processed_datetime = models.DateTimeField(
        null=True,
        blank=True,
        editable=False,
        verbose_name=_("処理日時"),
        help_text=_("Date the invite was processed"),
    )

    class Meta:
        verbose_name = _("組織招待")
        verbose_name_plural = verbose_name

    def __str__(self) -> str:
        return f"OrganizationInvite({self.organization.name} -> {self.email})"

    def create_organizationmembership(self, user: KippoUser):
        system_user = get_climanager_user()

        logger.info(f"Creating OrganizationMembership for {user.username} ({self.organization}) ...")
        # (user, organization) is unique_together: an invite to an organization the user already belongs to
        # only marks the invite complete.
        membership, created = OrganizationMembership.objects.get_or_create(
            user=user,
            organization=self.organization,
            defaults={
                "email": self.email,
                "is_project_manager": False,
                "is_developer": False,
                "created_by": system_user,
                "updated_by": system_user,
            },
        )
        logger.info(f"Creating OrganizationMembership for {user.username} ({self.organization}) ... DONE (created={created})")
        self.is_complete = True
        self.processed_datetime = timezone.now()
        self.save()

        # an invite grants admin access to its organization, whatever the invited email's domain
        if not (user.is_staff and user.is_active) and not user.is_api_readonly:
            logger.info(f"Updating User({user.username}) is_staff/is_active -> True")
            user.is_staff = True
            user.is_active = True
            user.save(update_fields=["is_staff", "is_active"])

        return membership

    def save(self, *args, **kwargs):
        if not self.expiration_date:
            # set expiration date to 7 days from now
            self.expiration_date = timezone.localdate() + timezone.timedelta(days=settings.ORGANIZATIONINVITE_EXPIRATION_DAYS)
        super().save(*args, **kwargs)


class PersonalHoliday(UserCreatedBaseModel):
    user = models.ForeignKey(KippoUser, on_delete=models.CASCADE, editable=True)
    is_half = models.BooleanField(default=False, help_text=_("Select if taking only a half day"))
    day = models.DateField()
    duration = models.SmallIntegerField(default=1, help_text=_("How many days (including weekends/existing holidays)"))

    class Meta:
        verbose_name = _("個人休日")
        verbose_name_plural = verbose_name
        ordering = ["-day"]
        indexes = (
            models.Index(
                fields=[
                    "user_id",
                    "day",
                ]
            ),
        )

    def __str__(self) -> str:
        return f"PersonalHoliday({self.user.username} [{self.day} ({self.duration})])"

    def get_weeklyeffort_hours(self, today: datetime.date | None = None) -> Generator:
        # "project": effort.project.name,
        # "week_start": effort.week_start.strftime("%Y%m%d"),
        # "user": effort.user.display_name,
        # "hours": effort.hours,
        if not today:
            today = timezone.localdate()
        public_holidays = set(PublicHoliday.objects.filter(day__gte=today, country=self.user.get_holiday_country()).values_list("day", flat=True))
        public_holidays.update(
            OrganizationHoliday.objects.filter(day__gte=today, organization__organizationmembership__user=self.user).values_list("day", flat=True)
        )
        c = Counter()
        for day_count in range(self.duration):
            target_day = self.day + timezone.timedelta(days=day_count)
            week_start = target_day - timezone.timedelta(days=target_day.weekday())
            if target_day.weekday() not in (SATURDAY, SUNDAY) and target_day not in public_holidays:
                if self.is_half:
                    hours = 4
                else:
                    hours = 8
                c[week_start.strftime("%Y%m%d")] += hours
        return (
            {
                "project": "PersonalHoliday",
                "week_start": week_start,
                "user": self.user.display_name,
                "hours": c[week_start],
            }
            for week_start in c
        )


class Country(models.Model):
    name = models.CharField(max_length=130, help_text=_("Name of Country"))
    alpha_2 = models.CharField(max_length=2, help_text=_("ISO-3166 2 letter abbreviation"))
    alpha_3 = models.CharField(max_length=3, help_text=_("ISO-3166 3 letter abbreviation"))
    country_code = models.CharField(max_length=3, help_text=_("ISO-3166 3 digit country-code"))
    region = models.CharField(max_length=50, help_text=_("Global Region"))

    def __str__(self) -> str:
        return f"({self.alpha_3}) {self.name} "


class PublicHoliday(models.Model):
    country = models.ForeignKey(Country, on_delete=models.CASCADE)
    name = models.CharField(max_length=150, help_text=_("Holiday Name"))
    day = models.DateField(db_index=True)

    class Meta:
        ordering = ["-day"]

    def __str__(self) -> str:
        return f"{self.name} {self.day} ({self.country.alpha_3})"


class OrganizationHoliday(UserCreatedBaseModel):
    """A holiday of one organization (会社休日, kippo#107), applied to its members and projects like a public holiday."""

    organization = models.ForeignKey(KippoOrganization, on_delete=models.CASCADE, related_name="holidays")
    name = models.CharField(max_length=150, help_text=_("Holiday Name"))
    day = models.DateField(db_index=True)

    class Meta:
        ordering = ["-day"]
        constraints = (models.UniqueConstraint(fields=["organization", "day"], name="unique_organization_holiday_day"),)

    def __str__(self) -> str:
        return f"{self.name} {self.day} ({self.organization.name})"


def organization_holiday_dates(
    organization_ids: Iterable, day_gte: datetime.date | None = None, day_lte: datetime.date | None = None
) -> dict[Any, set[datetime.date]]:
    """OrganizationHoliday dates per organization id, in one query."""
    holidays: dict[Any, set[datetime.date]] = defaultdict(set)
    organization_ids = {organization_id for organization_id in organization_ids if organization_id}
    if not organization_ids:
        return holidays
    queryset = OrganizationHoliday.objects.filter(organization_id__in=organization_ids)
    if day_gte:
        queryset = queryset.filter(day__gte=day_gte)
    if day_lte:
        queryset = queryset.filter(day__lte=day_lte)
    for organization_id, day in queryset.values_list("organization_id", "day"):
        holidays[organization_id].add(day)
    return holidays


def get_climanager_user() -> KippoUser:
    user = KippoUser.objects.get(username="cli-manager")
    return user


@receiver(pre_delete, sender=KippoUser)
def delete_kippouser_organizationmemberships(sender: type[KippoUser], instance: KippoUser, **_) -> None:  # noqa: ARG001
    membership_count = OrganizationMembership.objects.filter(user=instance).count()
    logger.info(f"Deleting ({membership_count}) OrganizationMembership(s) for User: {instance.username}")
    OrganizationMembership.objects.filter(user=instance).delete()


class SlackCommand(TimestampedModel):
    organization = models.ForeignKey(KippoOrganization, null=True, on_delete=models.CASCADE, help_text=_("Organization that created the command"))
    user = models.ForeignKey(KippoUser, null=True, on_delete=models.CASCADE, help_text=_("User that created the command"))
    is_valid = models.BooleanField(default=False, help_text=_("True if the command is valid"))
    sub_command = models.CharField(max_length=255, blank=True, default="", help_text=_("Command that was sent"))
    text = models.CharField(max_length=255, blank=True, default="", help_text=_("Text that was sent"))
    response_url = models.URLField(max_length=255, blank=True, default="", help_text=_("Response URL that was sent"))
    payload = models.JSONField(blank=True, default=dict, help_text=_("Payload that was sent"))
    processed_datetime = models.DateTimeField(null=True, blank=True, help_text=_("Date the command was processed"))

    def get_user_organization_membership(self) -> OrganizationMembership | None:
        """Get the OrganizationMembership for the user and organization."""
        if self.user and self.organization:
            try:
                return OrganizationMembership.objects.get(user=self.user, organization=self.organization)
            except OrganizationMembership.DoesNotExist:
                return None
        return None

    def get_text_without_subcommand(self) -> str | models.CharField:
        """Get the text without the subcommand."""
        if self.text and self.sub_command:
            return self.text.split(self.sub_command, 1)[-1].strip()
        return self.text


class AttendanceRecord(UserCreatedBaseModel):
    organization = models.ForeignKey(
        KippoOrganization, on_delete=models.CASCADE, help_text=_("Organization that created the command"), editable=False
    )
    date = models.DateField(default=timezone.localdate, help_text=_("Date of the attendance record"), editable=False)
    category = models.CharField(
        max_length=255,
        blank=True,
        default=AttendanceRecordCategory.START,
        choices=AttendanceRecordCategory.choices(),
        help_text=_("Category of the attendance record"),
    )
    entry_datetime = models.DateTimeField(default=timezone.localtime)
    source_command = models.ForeignKey(
        SlackCommand, on_delete=models.CASCADE, null=True, blank=True, editable=False, help_text=_("Slack command that created the attendance record")
    )

    def __str__(self) -> str:
        return f"AttendanceRecord({self.organization.github_organization_name}-{self.created_by.username} [{self.entry_datetime}] {self.category})"

    def _set_date_from_entry_datetime(self) -> None:
        """Set date to the entry's calendar date where the member (created_by) works."""
        if not self.entry_datetime:
            return
        entry_datetime = self._meta.get_field("entry_datetime").to_python(self.entry_datetime)
        if timezone.is_naive(entry_datetime):
            entry_datetime = timezone.make_aware(entry_datetime)  # the instant Django stores for a naive value
        member_timezone = resolve_timezone(self.created_by if self.created_by_id else None, self.organization if self.organization_id else None)
        self.date = entry_datetime.astimezone(member_timezone).date()

    def clean(self):
        self._set_date_from_entry_datetime()

    def save(self, *args, **kwargs):
        # The Slack commands save without clean(), so date is derived when the row is created.
        # Later saves leave it alone; an edit of entry_datetime in the admin goes through clean().
        if self._state.adding:
            self._set_date_from_entry_datetime()
        super().save(*args, **kwargs)

    def get_duration_timedelta(self) -> timezone.timedelta:
        """Get the timedelta for the duration the current AttendanceRecord to it's related START/BREAK_START record."""
        valid_calculation_categories = (AttendanceRecordCategory.END, AttendanceRecordCategory.BREAK_END)
        if self.category not in valid_calculation_categories:
            raise ValueError(f"Cannot calculate duration for category {self.category}. Only END or BREAK_END categories are valid.")

        if self.category == AttendanceRecordCategory.BREAK_END:
            start_category = AttendanceRecordCategory.BREAK_START
        elif self.category == AttendanceRecordCategory.END:
            start_category = AttendanceRecordCategory.START
        else:
            raise ValueError(f"Invalid category {self.category}, must be: {valid_calculation_categories}")

        # get START/BREAK_START record for the same user and organization
        start_record = (
            AttendanceRecord.objects.filter(
                created_by=self.created_by,
                organization=self.organization,
                category=start_category,
                entry_datetime__lt=self.entry_datetime,
            )
            .order_by("-entry_datetime")
            .first()
        )
        if not start_record:
            raise ValueError(
                f"No matching START/BREAK_START record found for user {self.created_by.username} in organization {self.organization.name}."
            )
        elapsed = self.entry_datetime - start_record.entry_datetime
        return elapsed


class AttendanceRecordCategoryManager(models.Manager):
    def __init__(self, *args, category: str, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.category = category

    def get_queryset(self):
        return super().get_queryset().filter(state=self.category)


class StartAttendanceRecord(AttendanceRecord):
    objects = AttendanceRecordCategoryManager(category=AttendanceRecordCategory.START)

    class Meta:
        verbose_name = _("出勤記録")
        verbose_name_plural = verbose_name
        ordering = ["-entry_datetime"]
        proxy = True

    def __str__(self) -> str:
        return f"StartAttendanceRecord({self.user.username} [{self.entry_datetime}])"


class EndAttendanceRecord(AttendanceRecord):
    objects = AttendanceRecordCategoryManager(category=AttendanceRecordCategory.END)

    class Meta:
        verbose_name = _("退勤記録")
        verbose_name_plural = verbose_name
        ordering = ["-entry_datetime"]
        proxy = True

    def __str__(self) -> str:
        return f"EndAttendanceRecord({self.user.username} [{self.entry_datetime}])"
