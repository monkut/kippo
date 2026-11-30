import datetime
import logging
import re
from abc import abstractmethod
from typing import TYPE_CHECKING

from django.conf import settings
from django.utils import timezone
from slack_sdk.web import SlackResponse, WebClient
from slack_sdk.webhook import WebhookResponse

if TYPE_CHECKING:
    from accounts.models import OrganizationMembership, SlackCommand


logger = logging.getLogger(__name__)

# A date at the start of the text, with an optional year and an optional time:
# "MM/DD", "YY/MM/DD HH:MM", "YYYY-MM-DD HH:MM". Text after it is never read as part of the date.
LEADING_DATETIME_PATTERN = re.compile(
    r"^(?:(?P<year>\d{4}|\d{2})[/-])?(?P<month>\d{1,2})[/-](?P<day>\d{1,2})(?![\d/-])"
    r"(?:\s+(?P<hour>\d{1,2}):(?P<minute>\d{2})(?!\d))?"
)
FULL_YEAR_LENGTH = 4
TWO_DIGIT_YEAR_BASE = 2000
# A date typed without a year that passed within this many days is that past day, when the upcoming date is preferred.
RECENTLY_PAST_DAYS = 31


class SubCommandBase:
    """Base class for all command classes."""

    DISPLAY_COMMAND_NAME: str = "未定義"
    DESCRIPTION: str = "未定義"
    ALIASES: set = {}

    @classmethod
    def _is_valid_subcommand_alias(cls, alias: str) -> bool:
        """Check if the alias is valid."""
        if alias.strip() not in cls.ALIASES:
            raise ValueError(f"Invalid subcommand alias: {alias} not in {cls.ALIASES}")
        return True

    @staticmethod
    def _member_timezone(command: "SlackCommand") -> datetime.tzinfo:
        """The timezone of the member who sent `command` (see KippoUser.get_timezone).

        Dates and times a member types, and the ones shown back, are in the timezone the member works in.
        """
        if command.user:
            return command.user.get_timezone(command.organization)
        return command.organization.get_timezone()

    @staticmethod
    def _channel_time_display(entry_datetime: datetime.datetime, command: "SlackCommand", format_string: str = "%H:%M") -> str:
        """`entry_datetime` as shown in the organization's shared channel.

        The member's local time. When that is not the organization's time, the zone is appended
        ("15:00 (PST)") so colleagues elsewhere do not read it as theirs.
        """
        display = entry_datetime.strftime(format_string)
        if entry_datetime.utcoffset() != entry_datetime.astimezone(command.organization.get_timezone()).utcoffset():
            display = f"{display} ({entry_datetime.tzname()})"
        return display

    @staticmethod
    def _candidate_dates(month: int, day: int, today: datetime.date) -> list[datetime.date]:
        """`month`/`day` in this year, the next and the previous one. A year without that day is left out (02/29)."""
        candidates = []
        for year in (today.year, today.year + 1, today.year - 1):
            try:
                candidates.append(datetime.date(year, month, day))
            except ValueError:
                continue
        return candidates

    @classmethod
    def _nearest_year(cls, month: int, day: int, today: datetime.date) -> int | None:
        """The year that puts `month`/`day` nearest to `today`: this year, the next or the previous one.

        A member who types "12/31" in January means last month; "01/02" in December means next month.
        None when the day exists in none of the three years (02/29).
        """
        candidates = cls._candidate_dates(month, day, today)
        if not candidates:
            return None
        return min(candidates, key=lambda candidate: abs((candidate - today).days)).year

    @classmethod
    def _upcoming_year(cls, month: int, day: int, today: datetime.date) -> int | None:
        """The year of the next `month`/`day` from `today` on, unless that day passed within the last RECENTLY_PAST_DAYS days.

        A holiday is booked ahead ("10/15" typed in April is this October) or registered shortly after it was taken
        ("12/20" typed on January 5th is last month). None when the day exists in none of the three years (02/29).
        """
        candidates = cls._candidate_dates(month, day, today)
        recently_past = [candidate for candidate in candidates if 0 < (today - candidate).days <= RECENTLY_PAST_DAYS]
        upcoming = sorted(candidate for candidate in candidates if candidate >= today)
        chosen = recently_past or upcoming
        return chosen[0].year if chosen else None

    @classmethod
    def _get_datetime_from_text(
        cls, text: str, tzinfo: datetime.tzinfo = settings.JST, time_required: bool = True, prefer_upcoming: bool = False
    ) -> datetime.datetime | None:
        """The datetime `text` starts with, read as a time in `tzinfo`. None when `text` does not start with one.

        Only the start of `text` is read (LEADING_DATETIME_PATTERN); the rest is the member's comment.
        A missing year is the one nearest to today in `tzinfo` (_nearest_year), or the one of the upcoming date
        when `prefer_upcoming` is True (_upcoming_year). A missing time is 00:00 when `time_required` is False,
        otherwise the text is not a datetime.
        """
        m = LEADING_DATETIME_PATTERN.match(text or "")
        if not m or (time_required and m["hour"] is None):
            logger.warning(f"unable to find datetime in text: '{text}'")
            return None

        month, day = int(m["month"]), int(m["day"])
        if m["year"]:
            year = int(m["year"]) + (0 if len(m["year"]) == FULL_YEAR_LENGTH else TWO_DIGIT_YEAR_BASE)
        else:
            missing_year = cls._upcoming_year if prefer_upcoming else cls._nearest_year
            year = missing_year(month, day, today=timezone.localdate(timezone=tzinfo))
        try:
            return datetime.datetime(year, month, day, int(m["hour"] or 0), int(m["minute"] or 0), tzinfo=tzinfo)
        except (TypeError, ValueError):  # TypeError: no year has this day
            logger.warning(f"unable to parse datetime: {m.group(0)}")
            return None

    @classmethod
    def _get_user_image_url(
        cls, web_client: WebClient, user_organization_membership: "OrganizationMembership", refresh_days: int = settings.REFRESH_SLACK_IMAGE_URL_DAYS
    ) -> str | None:
        """Get the user image URL from the Slack API."""
        min_update_datetime = timezone.now() - datetime.timedelta(days=refresh_days)  # period to update user image URL
        user_image_url = user_organization_membership.slack_image_url
        slack_user_id = user_organization_membership.slack_user_id
        logger.debug(f"updated_datetime={user_organization_membership.updated_datetime}")
        logger.debug(f"min_update_datetime={min_update_datetime}")

        if slack_user_id and (not user_image_url or (user_image_url and user_organization_membership.updated_datetime < min_update_datetime)):
            try:
                # get user icon image url
                result = web_client.users_info(user=slack_user_id)
                user_image_url = result["user"]["profile"].get("image_192", None)
                user_organization_membership.slack_image_url = user_image_url
                user_organization_membership.save()
                logger.info(
                    f"Updated OrganizationMembership.user_image_url for user {user_organization_membership.user.username} to {user_image_url}"
                )
            except Exception as e:
                logger.exception(f"Error processing attendance record for user {user_organization_membership.user}: {e.args}")
        return user_image_url

    @classmethod
    def _prepare_message_block_with_user_image(
        cls,
        message: str,
        web_client: WebClient,
        user_organization_membership: "OrganizationMembership",
        refresh_days: int = settings.REFRESH_SLACK_IMAGE_URL_DAYS,
    ) -> dict:
        user_image_url = cls._get_user_image_url(web_client, user_organization_membership, refresh_days=refresh_days)
        if user_image_url:
            logger.debug(f"User {user_organization_membership.user.display_name} has slack_image_url: {user_image_url}")
            # Output message with user SLACK image
            message_block = {
                "type": "context",
                "elements": [
                    {
                        "type": "image",
                        "image_url": user_image_url,
                        "alt_text": user_organization_membership.user.display_name,
                    },
                    {
                        "type": "mrkdwn",
                        "text": message,
                    },
                ],
            }
        else:
            logger.warning(f"User {user_organization_membership.user.display_name} has no slack_image_url: {user_image_url}")
            # Output message WITHOUT user SLACK image, fallback to :white_square:
            message_block = {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": message,
                },
            }
        return message_block

    @classmethod
    @abstractmethod
    def handle(cls, command: "SlackCommand") -> tuple[list[dict], SlackResponse | None, WebhookResponse]:
        """Handle the specific command."""
        raise NotImplementedError("Subclasses must implement this method.")
