"""The datetime a member types at the start of a Slack command (SubCommandBase._get_datetime_from_text)."""

import datetime
import zoneinfo

from django.test import SimpleTestCase
from freezegun import freeze_time

from commons.slackcommand.base import SubCommandBase

TOKYO = zoneinfo.ZoneInfo("Asia/Tokyo")
# 2026-11-20 12:00 JST
MID_NOVEMBER = "2026-11-20 03:00:00"
# 2027-01-05 12:00 JST
EARLY_JANUARY = "2027-01-05 03:00:00"
# 2026-12-28 12:00 JST
LATE_DECEMBER = "2026-12-28 03:00:00"
# 2026-12-31 16:00 UTC == 2027-01-01 01:00 JST
NEW_YEAR_IN_TOKYO_ONLY = "2026-12-31 16:00:00"


def parse(text: str, tzinfo: datetime.tzinfo = TOKYO, **kwargs) -> datetime.datetime | None:
    return SubCommandBase._get_datetime_from_text(text, tzinfo, **kwargs)


@freeze_time(MID_NOVEMBER)
class LeadingDatetimeTestCase(SimpleTestCase):
    """Only the start of the text is the datetime; the rest is the member's comment."""

    def test_date_and_time_without_a_year(self):
        for text in ("11/19 18:30", "11-19 18:30", "11/19  18:30"):
            with self.subTest(text=text):
                self.assertEqual(parse(text), datetime.datetime(2026, 11, 19, 18, 30, tzinfo=TOKYO))

    def test_given_year_is_used_as_typed(self):
        for text in ("2024/11/19 18:30", "2024-11-19 18:30", "24/11/19 18:30", "24-11-19 18:30"):
            with self.subTest(text=text):
                self.assertEqual(parse(text), datetime.datetime(2024, 11, 19, 18, 30, tzinfo=TOKYO))

    def test_comment_containing_a_slash_or_a_hyphen_does_not_hide_the_typed_time(self):
        for text in ("11/19 18:30 1/2日休み", "11/19 18:30 A/B/C", "11-19 18:30 12-05まで", "2026/11/19 18:30 a/b"):
            with self.subTest(text=text):
                self.assertEqual(parse(text), datetime.datetime(2026, 11, 19, 18, 30, tzinfo=TOKYO))

    def test_datetime_after_other_text_is_not_read(self):
        for text in ("あとで 11/19 18:30", "退勤しますよ", "", "none"):
            with self.subTest(text=text):
                self.assertIsNone(parse(text))

    def test_text_that_is_not_one_date_is_not_read(self):
        # day/month/year order, a range, a 3-digit year, an impossible date, an impossible time
        for text in ("19/11/2026 18:30", "11/19-11/21 18:30", "202/11/19 18:30", "13/45 18:30", "11/19 25:00"):
            with self.subTest(text=text):
                self.assertIsNone(parse(text))

    def test_date_without_a_time_is_not_a_datetime_unless_the_time_is_optional(self):
        for text in ("11/19", "11/19 年末", "11/19 年末 18:30"):
            with self.subTest(text=text):
                self.assertIsNone(parse(text))
                self.assertEqual(parse(text, time_required=False), datetime.datetime(2026, 11, 19, 0, 0, tzinfo=TOKYO))

    def test_typed_time_is_kept_when_the_time_is_optional(self):
        self.assertEqual(parse("11/19 13:00 午後から", time_required=False), datetime.datetime(2026, 11, 19, 13, 0, tzinfo=TOKYO))


class NearestYearTestCase(SimpleTestCase):
    """A date typed without a year is in the year that puts it nearest to today."""

    @freeze_time(EARLY_JANUARY)
    def test_december_typed_in_january_is_last_month(self):
        self.assertEqual(parse("12/31 18:30"), datetime.datetime(2026, 12, 31, 18, 30, tzinfo=TOKYO))

    @freeze_time(LATE_DECEMBER)
    def test_january_typed_in_december_is_next_month(self):
        self.assertEqual(parse("01/02 09:00"), datetime.datetime(2027, 1, 2, 9, 0, tzinfo=TOKYO))
        self.assertEqual(parse("01/04", time_required=False), datetime.datetime(2027, 1, 4, 0, 0, tzinfo=TOKYO))

    @freeze_time(MID_NOVEMBER)
    def test_dates_within_half_a_year_stay_in_the_current_year(self):
        self.assertEqual(parse("11/20 09:00"), datetime.datetime(2026, 11, 20, 9, 0, tzinfo=TOKYO))
        self.assertEqual(parse("06/15 09:00"), datetime.datetime(2026, 6, 15, 9, 0, tzinfo=TOKYO))
        self.assertEqual(parse("12/31 09:00"), datetime.datetime(2026, 12, 31, 9, 0, tzinfo=TOKYO))

    @freeze_time(NEW_YEAR_IN_TOKYO_ONLY)
    def test_today_is_the_date_in_the_given_timezone(self):
        # 07/02 is 182 days before 2026-12-31 (today in UTC) and 182 days after 2027-01-01 (today in Tokyo)
        self.assertEqual(parse("07/02 09:00", datetime.UTC), datetime.datetime(2026, 7, 2, 9, 0, tzinfo=datetime.UTC))
        self.assertEqual(parse("07/02 09:00", TOKYO), datetime.datetime(2027, 7, 2, 9, 0, tzinfo=TOKYO))

    def test_leap_day_is_in_the_nearest_year_that_has_one(self):
        with freeze_time("2027-06-01 03:00:00"):
            self.assertEqual(parse("02/29 09:00"), datetime.datetime(2028, 2, 29, 9, 0, tzinfo=TOKYO))
        with freeze_time("2029-01-10 03:00:00"):
            self.assertEqual(parse("02/29 09:00"), datetime.datetime(2028, 2, 29, 9, 0, tzinfo=TOKYO))

    @freeze_time("2026-06-01 03:00:00")
    def test_leap_day_with_no_leap_year_nearby_is_not_read(self):
        self.assertIsNone(parse("02/29 09:00"))


class UpcomingYearTestCase(SimpleTestCase):
    """With `prefer_upcoming`, a date typed without a year is the upcoming one, unless it passed within the last 31 days."""

    @freeze_time("2026-04-10 03:00:00")  # 2026-04-10 12:00 JST
    def test_date_more_than_half_a_year_ahead_stays_in_the_current_year(self):
        # nearest-year reads this as 2025-10-15
        self.assertEqual(parse("10/15", time_required=False), datetime.datetime(2025, 10, 15, 0, 0, tzinfo=TOKYO))
        self.assertEqual(parse("10/15", time_required=False, prefer_upcoming=True), datetime.datetime(2026, 10, 15, 0, 0, tzinfo=TOKYO))

    @freeze_time("2026-04-10 03:00:00")
    def test_today_is_upcoming(self):
        self.assertEqual(parse("04/10", time_required=False, prefer_upcoming=True), datetime.datetime(2026, 4, 10, 0, 0, tzinfo=TOKYO))

    @freeze_time("2026-04-10 03:00:00")
    def test_date_within_the_last_31_days_is_the_past_one(self):
        for text, expected in (("04/09", datetime.date(2026, 4, 9)), ("03/10", datetime.date(2026, 3, 10))):
            with self.subTest(text=text):
                self.assertEqual(parse(text, time_required=False, prefer_upcoming=True).date(), expected)

    @freeze_time("2026-04-10 03:00:00")
    def test_date_more_than_31_days_ago_is_next_year(self):
        for text, expected in (("03/09", datetime.date(2027, 3, 9)), ("01/15", datetime.date(2027, 1, 15))):
            with self.subTest(text=text):
                self.assertEqual(parse(text, time_required=False, prefer_upcoming=True).date(), expected)

    @freeze_time(EARLY_JANUARY)
    def test_december_typed_in_early_january_is_last_month(self):
        self.assertEqual(parse("12/20", time_required=False, prefer_upcoming=True), datetime.datetime(2026, 12, 20, 0, 0, tzinfo=TOKYO))

    @freeze_time(LATE_DECEMBER)
    def test_january_typed_in_december_is_next_month(self):
        self.assertEqual(parse("01/04", time_required=False, prefer_upcoming=True), datetime.datetime(2027, 1, 4, 0, 0, tzinfo=TOKYO))

    @freeze_time(NEW_YEAR_IN_TOKYO_ONLY)
    def test_today_is_the_date_in_the_given_timezone(self):
        # 12/31 is today in UTC and yesterday in Tokyo
        self.assertEqual(parse("12/31", datetime.UTC, time_required=False, prefer_upcoming=True).date(), datetime.date(2026, 12, 31))
        self.assertEqual(parse("12/31", TOKYO, time_required=False, prefer_upcoming=True).date(), datetime.date(2026, 12, 31))
        # 11/30 is 31 days ago in UTC and 32 days ago in Tokyo
        self.assertEqual(parse("11/30", datetime.UTC, time_required=False, prefer_upcoming=True).date(), datetime.date(2026, 11, 30))
        self.assertEqual(parse("11/30", TOKYO, time_required=False, prefer_upcoming=True).date(), datetime.date(2027, 11, 30))

    @freeze_time("2026-06-01 03:00:00")
    def test_leap_day_with_no_leap_year_nearby_is_not_read(self):
        self.assertIsNone(parse("02/29", time_required=False, prefer_upcoming=True))

    @freeze_time("2027-06-01 03:00:00")
    def test_leap_day_is_in_the_next_year_that_has_one(self):
        self.assertEqual(parse("02/29", time_required=False, prefer_upcoming=True), datetime.datetime(2028, 2, 29, 0, 0, tzinfo=TOKYO))
