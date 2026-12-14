"""Project effort / progress calculations.

Single home for the numbers shown by the REST API, the Django admin, the project status view and
the Slack report. Imported by `projects.models`, so this module must not import it at module level.
"""

import datetime
from collections.abc import Collection, Iterable, Mapping
from typing import TYPE_CHECKING, Any

from accounts.models import PublicHoliday, organization_holiday_dates
from commons.functions import first_of_month, first_of_next_month, last_of_month
from django.conf import settings

if TYPE_CHECKING:
    from accounts.models import KippoOrganization

    from ..definitions import ProjectProgressStatus
    from ..models import KippoProject

SATURDAY_WEEKDAY = 5
ONE_DAY = datetime.timedelta(days=1)

# 稼働状況 level: current effort compared with the effort expected at this point of the schedule.
EFFORT_LEVEL_NEUTRAL = "neutral"  # nothing to compare
EFFORT_LEVEL_SUCCESS = "success"  # at or under the expected effort
EFFORT_LEVEL_WARNING = "warning"  # over the expected effort
EFFORT_LEVEL_DANGER = "danger"  # over by more than PROJECT_STATUS_REPORT_EXCEEDING_THRESHOLD percent
EFFORT_LEVELS = (EFFORT_LEVEL_NEUTRAL, EFFORT_LEVEL_SUCCESS, EFFORT_LEVEL_WARNING, EFFORT_LEVEL_DANGER)


def public_holidays_by_country(country_ids: Iterable[int]) -> dict[int, set[datetime.date]]:
    """Public-holiday dates per country id, in one query."""
    holidays: dict[int, set[datetime.date]] = {}
    country_ids = {country_id for country_id in country_ids if country_id}
    if not country_ids:
        return holidays
    for country_id, day in PublicHoliday.objects.filter(country_id__in=country_ids).values_list("country_id", "day"):
        holidays.setdefault(country_id, set()).add(day)
    return holidays


def holidays_by_organization(organizations: Iterable["KippoOrganization"]) -> dict[Any, set[datetime.date]]:
    """Holiday dates per organization id: its default_holiday_country's public holidays and its OrganizationHolidays (kippo#107).

    Two queries whatever the number of organizations.
    """
    organizations = {organization.id: organization for organization in organizations}.values()
    public = public_holidays_by_country(organization.default_holiday_country_id for organization in organizations)
    own = organization_holiday_dates(organization.id for organization in organizations)
    return {organization.id: public.get(organization.default_holiday_country_id, set()) | own[organization.id] for organization in organizations}


def project_period_holidays(project: "KippoProject") -> set[datetime.date]:
    """Public holidays of the project organization's country and the organization's holidays inside the project period."""
    holidays = organization_holiday_dates([project.organization_id], project.start_date, project.target_date)[project.organization_id]
    country = project.organization.default_holiday_country
    if country:
        holidays |= set(
            PublicHoliday.objects.filter(country=country, day__gte=project.start_date, day__lte=project.target_date).values_list("day", flat=True)
        )
    return holidays


def expected_effort_hours(
    project: "KippoProject", at_dates: Iterable[datetime.date], holidays: Collection[datetime.date] | None = None
) -> dict[datetime.date, float | None]:
    """Effort hours the project is expected to have consumed by each of `at_dates`.

    The budget (`allocated_effort_hours`) is spread evenly over the workdays (weekdays that are not
    public holidays) between `start_date` and `target_date`. A date after `target_date` expects the
    whole budget. The value is None for a date before `start_date`, and for every date when the
    project has no period, no budget or no workdays.

    `holidays` may be a precomputed collection of holiday dates (only membership is tested), which
    saves the PublicHoliday query in list contexts. One walk over the project period serves every date.
    """
    expected: dict[datetime.date, float | None] = dict.fromkeys(at_dates)
    budget_hours = project.allocated_effort_hours
    if not (project.start_date and project.target_date and budget_hours):
        return expected
    if all(at_date < project.start_date for at_date in expected):
        return expected
    if holidays is None:
        holidays = project_period_holidays(project)

    workdays = 0
    workdays_by_date: dict[datetime.date, int] = {}
    current_date = project.start_date
    while current_date <= project.target_date:
        if current_date.weekday() < SATURDAY_WEEKDAY and current_date not in holidays:
            workdays += 1
        workdays_by_date[current_date] = workdays
        current_date += ONE_DAY
    if not workdays:
        return expected

    hours_per_workday = budget_hours / workdays
    for at_date in expected:
        if at_date >= project.start_date:
            expected[at_date] = hours_per_workday * workdays_by_date.get(at_date, workdays)
    return expected


def _rounded_hours(hours: float | None) -> float | None:
    return None if hours is None else round(hours, 1)


def project_effort_series(
    project: "KippoProject",
    weekly_hours: Mapping[datetime.date, float],
    month_start: datetime.date,
    today: datetime.date,
    holidays: Collection[datetime.date] | None = None,
) -> dict:
    """Month-by-month 稼働推移 series of one project around the month starting `month_start` (kippo#106).

    `weekly_hours` is the project's logged hours per `week_start`. A week belongs to the month its
    `week_start` falls in; effort logged in a month before the start date counts in the start month,
    and effort logged in a month after the target date counts in the end month.
    `months` runs, without gaps, over the project period, every month with logged effort and
    `month_start`: cumulative `actual_hours` at month end (None for a month after `today` without
    logged effort) and `expected_hours` at month end (None for a month outside the project period).

    `actual_hours_before_month` and `expected_hours_at_month_end` are the two values the assignments
    matrix compares with the month's assigned hours.
    """
    month_end = last_of_month(month_start)
    start_month = first_of_month(project.start_date) if project.start_date else datetime.date.min
    end_month = max(first_of_month(project.target_date), start_month) if project.target_date else datetime.date.max
    hours_by_month: dict[datetime.date, float] = {}
    for week_start, hours in weekly_hours.items():
        effort_month = min(max(first_of_month(week_start), start_month), end_month)
        hours_by_month[effort_month] = hours_by_month.get(effort_month, 0) + hours

    has_period = bool(project.start_date and project.target_date)
    month_starts = {month_start, *hours_by_month}
    if has_period:
        month_starts.update((first_of_month(project.start_date), first_of_month(project.target_date)))
    sorted_months = []
    current_month = min(month_starts)
    while current_month <= max(month_starts):
        sorted_months.append(current_month)
        current_month = first_of_next_month(current_month)

    in_period = {month for month in sorted_months if has_period and last_of_month(month) >= project.start_date and month <= project.target_date}
    expected = expected_effort_hours(project, [*(last_of_month(month) for month in in_period), month_end], holidays)

    months = []
    cumulative_hours = 0
    for month in sorted_months:
        cumulative_hours += hours_by_month.get(month, 0)
        months.append(
            {
                "month": month,
                "actual_hours": cumulative_hours if month <= today or month in hours_by_month else None,
                "expected_hours": _rounded_hours(expected[last_of_month(month)]) if month in in_period else None,
            }
        )
    return {
        "project": project.id,
        "day_workhours": project.organization.day_workhours,
        "allocated_effort_hours": project.allocated_effort_hours,
        "actual_hours_before_month": sum(hours for month, hours in hours_by_month.items() if month < month_start),
        "expected_hours_at_month_end": _rounded_hours(expected[month_end]),
        "months": months,
    }


def effort_level(progress_status: "ProjectProgressStatus") -> str:
    """稼働状況 level for a progress status. One of EFFORT_LEVELS."""
    difference_percentage = progress_status.get_difference_percentage()
    if difference_percentage is None:
        return EFFORT_LEVEL_NEUTRAL
    if difference_percentage > settings.PROJECT_STATUS_REPORT_EXCEEDING_THRESHOLD:
        return EFFORT_LEVEL_DANGER
    if difference_percentage > 0:
        return EFFORT_LEVEL_WARNING
    return EFFORT_LEVEL_SUCCESS


def effort_meter(progress_status: "ProjectProgressStatus") -> dict | None:
    """Values for the 稼働状況 meter, or None when the project has no budget or no expected effort.

    fill_percentage is current effort over max(budget, current effort): the budget ratio, capped at
    100% once the project is over budget.
    """
    if not (progress_status.allocated_effort_hours and progress_status.expected_effort_hours):
        return None
    current_hours = progress_status.current_effort_hours or 0
    max_hours = max(progress_status.allocated_effort_hours, current_hours)
    return {
        "level": effort_level(progress_status),
        "fill_percentage": round(current_hours / max_hours * 100, 1) if current_hours > 0 else 0,
        "difference_percentage": progress_status.get_difference_percentage(),
    }


def user_effort_shares(user_effort_rows: Iterable[dict], total_hours: float) -> list[dict]:
    """Each user's hours and share of the project's logged effort.

    `user_effort_rows` are `ProjectWeeklyEffort` rows grouped by user, carrying `user__id`,
    `user__username`, `user__first_name`, `user__last_name` and `user_hours`.
    """
    shares = []
    for row in user_effort_rows:
        display_name = f"{row['user__first_name'] or ''} {row['user__last_name'] or ''}".strip() or row["user__username"]
        user_hours = row["user_hours"] or 0
        shares.append(
            {
                "user_id": row["user__id"],
                "username": row["user__username"],
                "display_name": display_name,
                "hours": user_hours,
                "percentage": (user_hours / total_hours) * 100 if total_hours > 0 else 0,
            }
        )
    return shares
