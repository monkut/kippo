import logging
from collections import defaultdict

from commons.scheduling import MONDAY_ONLY, WORKDAYS, due_organizations, run_for_each
from django.utils import timezone

from ..models import KippoProject, ProjectMonthlyCost

logger = logging.getLogger(__name__)


def run_weeklyprojectstatus(event: dict | None, context: dict | None) -> list:  # noqa: ARG001
    """Run weekly project status: Monday 9:00 of each organization."""
    from accounts.models import KippoOrganization

    from projects.slackcommand.managers import ProjectSlackManager

    organizations_with_reporting_enabled = KippoOrganization.objects.filter(enable_slack_channel_reporting=True)

    logger.info(f"len(organizations_with_reporting_enabled)={len(organizations_with_reporting_enabled)}")

    def post_status(organization: KippoOrganization) -> list:
        logger.info(f"Calling ProjectSlackManager.post_weekly_project_status() for ({organization.name}) ...")
        block_groups, _ = ProjectSlackManager(organization=organization).post_weekly_project_status()
        logger.info(f"Calling ProjectSlackManager.post_weekly_project_status() for ({organization.name}) ... DONE")
        return block_groups

    organizations = due_organizations(organizations_with_reporting_enabled, event, weekdays=MONDAY_ONLY)
    return [group for block_groups in run_for_each("run_weeklyprojectstatus", organizations, post_status) for group in block_groups]


def run_weeklyeffort_close_reminder(event: dict | None, context: dict | None) -> list:  # noqa: ARG001
    """週間稼働の締め24時間前に、未入力メンバを @メンションして組織のSlackチャンネルへ通知する (kippo#33 / #3).

    日次のスケジュールジョブ。締めが前方24時間ウィンドウに入る組織のみ通知する。
    締め日時は全組織 JST (get_weeklyeffort_close_datetime) のため、このジョブは組織のタイムゾーンに関わらず日本時間の固定時刻に1日1回実行する。
    """
    from accounts.models import KippoOrganization

    from projects.services.weekly_effort_reminder import WeeklyEffortCloseReminderManager

    organizations = KippoOrganization.objects.exclude(slack_api_token="").exclude(slack_channel_name="")
    logger.info(f"run_weeklyeffort_close_reminder: checking {len(organizations)} organization(s) for upcoming close")

    def post_reminder(organization: KippoOrganization) -> dict | None:
        blocks = WeeklyEffortCloseReminderManager(organization=organization).post()
        if not blocks:
            return None
        logger.info(f"posted weekly-effort close reminder for ({organization.name})")
        return {"organization": organization.name, "blocks": blocks}

    return [posted for posted in run_for_each("run_weeklyeffort_close_reminder", organizations, post_reminder) if posted]


def run_project_cost_reports(event: dict | None, context: dict | None) -> list:  # noqa: ARG001
    """Check KippoProject.enable_cost_report value, if true, prepare 'slack' cost report and post to registered channel.

    Workdays 9:00 of the project's organization.
    """
    from accounts.models import KippoOrganization

    from ..reports.functions import send_project_cost_report

    organizations = KippoOrganization.objects.filter(kippoproject__enable_cost_report=True).distinct()
    due_organization_ids = [organization.pk for organization in due_organizations(organizations, event, weekdays=WORKDAYS)]
    projects = KippoProject.objects.filter(enable_cost_report=True, organization__in=due_organization_ids)
    monthlycost_by_project: dict[KippoProject, dict] = defaultdict(
        lambda: {
            "cumulative": 0.0,
            "current_month_cost": 0.0,
            "current_month_itemized_cost": None,
        }
    )

    # Get current month (first day of month for comparison)
    today = timezone.localdate()
    current_month_start = today.replace(day=1)

    for monthly_cost in ProjectMonthlyCost.objects.filter(project__in=projects):
        monthlycost_by_project[monthly_cost.project]["cumulative"] += monthly_cost.cost
        if monthly_cost.month == current_month_start:
            monthlycost_by_project[monthly_cost.project]["current_month_cost"] = monthly_cost.cost
            monthlycost_by_project[monthly_cost.project]["current_month_itemized_cost"] = monthly_cost.itemized_cost

    current_month_str = current_month_start.isoformat()

    def dispatch_report(project: KippoProject) -> dict:
        cost_data = monthlycost_by_project[project]
        # send_project_cost_report is decorated with @task, returns LambdaAsyncResponse (not JSON serializable)
        send_project_cost_report(
            project_id=str(project.pk),
            cumulative_cost=cost_data["cumulative"],
            current_month_cost=cost_data["current_month_cost"],
            current_month=current_month_str,
            current_month_itemized_cost=cost_data["current_month_itemized_cost"],
        )
        return {"project_id": str(project.pk), "project_name": project.name}

    return run_for_each("run_project_cost_reports", projects, dispatch_report)
