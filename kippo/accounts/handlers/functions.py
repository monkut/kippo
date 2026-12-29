import datetime
import logging
from collections.abc import Iterable

from commons.functions import escape_slack_mrkdwn
from commons.scheduling import WORKDAYS, due_organizations, run_for_each
from django.conf import settings
from django.utils import timezone
from slack_sdk.web import WebClient

from ..models import KippoOrganization, KippoUser, OrganizationMembership, PersonalHoliday

logger = logging.getLogger(__name__)


def _get_persionalholidays_for_date(
    users: Iterable[KippoUser],
    read_behind_buffer_days: int = settings.PERSONALHOLIDAY_READ_BEHIND_BUFFER_DAYS,
    organization: KippoOrganization | None = None,
) -> list[tuple[KippoUser, PersonalHoliday]]:
    """
    Get PersonalHoliday entries from the last {read_behind_buffer_days} days that cover today and return,
    a list of (KippoUser, PersonalHoliday) with one entry per user.

    PersonalHoliday.day is a date on the holiday-taker's calendar, so "today" is each user's own
    today (KippoUser.get_timezone(organization)).
    """
    today_by_user_id = {user.pk: timezone.localdate(timezone=user.get_timezone(organization)) for user in users}
    if not today_by_user_id:
        return []
    search_start_date = min(today_by_user_id.values()) - timezone.timedelta(days=read_behind_buffer_days)
    existing_personalholiday_entries = PersonalHoliday.objects.filter(
        user__in=today_by_user_id,
        day__gte=search_start_date,
        day__lte=max(today_by_user_id.values()),
    ).select_related("user")
    personalholiday_by_user = {}
    for entry in existing_personalholiday_entries:
        today = today_by_user_id[entry.user_id]
        # PersonalHoliday covers `duration` days starting from (and including) `day`
        if entry.day > today or entry.day + timezone.timedelta(days=entry.duration) <= today:
            continue
        # a user may have multiple overlapping entries -- report once, full-day takes precedence over half-day
        existing_entry = personalholiday_by_user.get(entry.user)
        if existing_entry is None or (existing_entry.is_half and not entry.is_half):
            personalholiday_by_user[entry.user] = entry
    return list(personalholiday_by_user.items())


def _prepare_organization_user_status_blocks(
    organization: KippoOrganization, web_client: WebClient, include_no_personalholidays: bool = False, today: datetime.date | None = None
) -> tuple[list[dict], list[tuple[KippoUser, PersonalHoliday]]]:
    """Blocks for the members on holiday today, each by their own calendar. `today` is only the date shown when nobody is."""
    from commons.slackcommand.base import SubCommandBase

    today = today or timezone.localdate()

    # get organization members (holiday_country backs each member's timezone)
    organization_memberships = list(
        OrganizationMembership.objects.filter(organization=organization)
        .select_related("user__holiday_country")
        .order_by("user__last_name", "user__first_name")
    )
    organization_users = [membership.user for membership in organization_memberships]
    organizationmembership_by_username = {membership.user.username: membership for membership in organization_memberships}

    user_persionalholidays = _get_persionalholidays_for_date(
        organization_users,
        read_behind_buffer_days=settings.PERSONALHOLIDAY_READ_BEHIND_BUFFER_DAYS,
        organization=organization,
    )
    logger.info(f"Found {len(user_persionalholidays)} users with PersonalHoliday in organization {organization.name}")
    if not user_persionalholidays:
        logger.info(
            f"-- if PersonalHoliday output is expected, check KippoOrganization {organization.name} settings: "
            f"slack_attendance_report_channel, enable_slack_channel_reporting"
        )
    user_status_blocks = []
    for user, persionalholiday in user_persionalholidays:
        logger.info(f"User {user.username} has PersonalHoliday: {persionalholiday}")
        user_organization_membership = organizationmembership_by_username.get(user.username, None)
        user_image_url = SubCommandBase._get_user_image_url(
            web_client, user_organization_membership, refresh_days=settings.REFRESH_SLACK_IMAGE_URL_DAYS
        )

        half_day_text = "半休" if persionalholiday.is_half else "全休"
        if user_image_url:
            logger.debug(f"User {user.username} has slack_image_url: {user_image_url}")
            # Output message with user SLACK image
            user_status_blocks.append(
                {
                    "type": "context",
                    "elements": [
                        {
                            "type": "image",
                            "image_url": user_image_url,
                            "alt_text": user.display_name,
                        },
                        {
                            "type": "mrkdwn",
                            "text": f"*{escape_slack_mrkdwn(user.display_name)}* 本日 {half_day_text}します。",
                        },
                    ],
                }
            )
        else:
            logger.warning(f"User {user.username} has no slack_image_url: {user_image_url}")
            # Output message WITHOUT user SLACK image, fallback to :white_square:
            user_status_blocks.append(
                {
                    "type": "section",
                    "text": {
                        "type": "mrkdwn",
                        "text": f":white_square: *{escape_slack_mrkdwn(user.display_name)}* 本日 {half_day_text}します。",
                    },
                }
            )
    if not user_status_blocks and include_no_personalholidays:
        logger.info(f"No PersonalHoliday entries found for organization {organization.name} on {today}")
        user_status_blocks.append(
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": f"今日（{today}）休む予定のメンバーはみつかりません。",
                },
            }
        )
    return user_status_blocks, user_persionalholidays


def _post_organization_personalholidays(organization: KippoOrganization) -> tuple[list[tuple[KippoUser, PersonalHoliday]], list[dict]]:
    """Post one organization's report. Returns the members on holiday and the posted blocks."""
    web_client = WebClient(token=organization.slack_api_token)
    user_status_blocks, user_persionalholidays = _prepare_organization_user_status_blocks(organization, web_client)
    if not user_status_blocks:
        return user_persionalholidays, []
    today = timezone.localdate(timezone=organization.get_timezone())
    report_blocks = [
        {
            "type": "header",
            "text": {
                "type": "plain_text",
                "text": f"本日({today})休む予定のメンバー",
            },
        },
        *user_status_blocks,
    ]
    attendance_report_channel = organization.slack_attendance_report_channel
    web_send_response = web_client.chat_postMessage(channel=attendance_report_channel, blocks=report_blocks)
    logger.debug(f"Posted PersonalHoliday report to {attendance_report_channel} for organization {organization.name}, response: {web_send_response}")
    return user_persionalholidays, report_blocks


def post_personalholidays(event: dict | None = None, context: dict | None = None) -> tuple[list, list]:  # noqa: ARG001
    """Post PersonalHoliday to Slack: workdays 9:00 of each organization."""
    # get latest attendance record for each user/organization for the today
    enabled_organizations = KippoOrganization.objects.filter(
        slack_attendance_report_channel__isnull=False,
        enable_slack_channel_reporting=True,
    )
    logger.info(f"Found {enabled_organizations.count()} enabled KippoOrganization")
    organizations = due_organizations(enabled_organizations, event, weekdays=WORKDAYS)
    user_persionalholidays = []
    personalholidays_report_blocks = []
    for organization_personalholidays, report_blocks in run_for_each("post_personalholidays", organizations, _post_organization_personalholidays):
        user_persionalholidays.extend(organization_personalholidays)
        personalholidays_report_blocks = report_blocks or personalholidays_report_blocks
    serializable_user_persionalholidays = [
        {
            "user": user.username,
            "personal_holiday": {
                "day": persionalholiday.day.isoformat(),
                "duration": persionalholiday.duration,
                "is_half": persionalholiday.is_half,
            },
        }
        for user, persionalholiday in user_persionalholidays
    ]
    return serializable_user_persionalholidays, personalholidays_report_blocks
