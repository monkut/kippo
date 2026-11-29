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
