from django.urls import path

from . import views
from .cli_login import cli_login

urlpatterns = [
    path("cli-login/", cli_login, name="cli_login"),
    path("members/", views.view_organization_members, name="view_organization_members"),
    path("slack/webhook/<uuid:organization_id>/slack/events", views.organization_slack_webhook, name="view_organization_slack_webhook"),
]
