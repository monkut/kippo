from commons.definitions import StringEnumWithChoices

# Query param the org-scoped KippoUser autocomplete pins on its AJAX endpoint; KippoUserAdmin.
# get_search_results reads it to narrow the dropdown to a single organization's members
# (プロジェクトマネージャー on the project admin).
KIPPOUSER_AUTOCOMPLETE_ORGANIZATION_PARAM = "organization"

# KippoOrganization credentials that only superusers see in the admin: they sign webhooks and act as the org's Slack bot.
ORGANIZATION_SUPERUSER_ONLY_FIELDS = ("github_webhook_secret", "slack_api_token", "slack_signing_secret")


class AttendanceRecordCategory(StringEnumWithChoices):
    START = "start"
    BREAK_START = "break_start"
    BREAK_END = "break_end"
    END = "end"


DEACTIVATED_USER_MESSAGE = "This account is deactivated. Ask an administrator of your organization to reactivate it."
