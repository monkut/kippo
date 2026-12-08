"""
Populate blank OrganizationMembership.slack_user_id (and slack_username) from Slack, matched by email.

Requires the organization's Slack bot token to have the `users:read` and `users:read.email` scopes.

Can be run via zappa with the command:

    zappa manage prod "fill_slack_user_ids --github-organization-name {MY ORG GITHUB NAME} --dry-run"
"""

from argparse import ArgumentParser

from django.core.management.base import BaseCommand, CommandError
from django.utils.translation import gettext as _
from slack_sdk import WebClient
from slack_sdk.errors import SlackApiError

from accounts.models import KippoOrganization, OrganizationMembership

# token-level errors: every lookup would fail, so stop instead of reporting each member as NOTFOUND
SLACK_TOKEN_ERRORS = {"invalid_auth", "not_authed", "missing_scope", "token_revoked", "account_inactive"}


class Command(BaseCommand):
    help = __doc__

    def add_arguments(self, parser: ArgumentParser):
        parser.add_argument(
            "-o",
            "--github-organization-name",
            type=str,
            required=True,
            help=_("KippoOrganization to populate Slack user IDs for."),
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            default=False,
            help=_("Report matches without saving."),
        )

    def handle(self, *args, **options):
        github_organization_name = options["github_organization_name"]
        dry_run = options["dry_run"]
        try:
            organization = KippoOrganization.objects.get(github_organization_name=github_organization_name)
        except KippoOrganization.DoesNotExist as e:
            raise CommandError(
                f'Given "--github-organization-name" does not exist in registered KippoOrganizations: {github_organization_name}'
            ) from e
        if not organization.slack_api_token:
            raise CommandError(f"KippoOrganization({github_organization_name}) has no slack_api_token")

        client = WebClient(token=organization.slack_api_token)
        memberships = (
            OrganizationMembership.objects.filter(organization=organization, slack_user_id="", user__is_active=True)
            .select_related("user")
            .order_by("user__username")
        )
        updated_count = 0
        for membership in memberships:
            username = membership.user.username
            email = membership.email or membership.user.email
            if not email:
                self.stdout.write(f"SKIP     {username}: no email")
                continue
            try:
                slack_user = client.users_lookupByEmail(email=email)["user"]
            except SlackApiError as e:
                error = e.response.get("error")
                if error in SLACK_TOKEN_ERRORS:
                    raise CommandError(f"Slack token error ({error}): check the bot token and its users:read.email scope") from e
                self.stdout.write(f"NOTFOUND {username} {email}: {error}")
                continue

            self.stdout.write(
                f"FOUND    {username} {email} -> slack_user_id={slack_user['id']} "
                f"slack_username={slack_user['name']} (was {membership.slack_username!r})"
            )
            updated_count += 1
            if dry_run:
                continue
            membership.slack_user_id = slack_user["id"]
            membership.slack_username = slack_user["name"]
            membership.save(update_fields=["slack_user_id", "slack_username", "updated_datetime"])

        action = "would update" if dry_run else "updated"
        self.stdout.write(self.style.SUCCESS(f"{action} {updated_count} membership(s)"))
