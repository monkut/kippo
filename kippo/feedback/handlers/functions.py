import logging

from commons.scheduling import MONDAY_ONLY, due_organizations, run_for_each

logger = logging.getLogger(__name__)


def run_weeklyfeedbacksummary(event: dict | None, context: dict | None) -> list:  # noqa: ARG001
    """Run weekly feedback summary across all organizations that have Slack reporting enabled: Monday 9:00 of each organization."""
    from accounts.models import KippoOrganization

    from feedback.slackcommand.managers import FeedbackSlackManager

    organizations_with_reporting_enabled = KippoOrganization.objects.filter(enable_slack_channel_reporting=True)
    logger.info(f"len(organizations_with_reporting_enabled)={len(organizations_with_reporting_enabled)}")

    def post_summary(organization: KippoOrganization) -> list[list[dict]]:
        logger.info(f"Calling FeedbackSlackManager.post_weekly_feedback_summary() for ({organization.name}) ...")
        block_groups, _ = FeedbackSlackManager(organization=organization).post_weekly_feedback_summary()
        logger.info(f"Calling FeedbackSlackManager.post_weekly_feedback_summary() for ({organization.name}) ... DONE")
        return block_groups

    organizations = due_organizations(organizations_with_reporting_enabled, event, weekdays=MONDAY_ONLY)
    return [group for block_groups in run_for_each("run_weeklyfeedbacksummary", organizations, post_summary) for group in block_groups]
