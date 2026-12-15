"""Create the GitHub organization project (ProjectsV2) linked to a KippoProject.

Shared by the admin action and the ``POST /api/projects/{id}/github-project/`` endpoint.
"""

import logging
from dataclasses import dataclass

from accounts.models import KippoUser
from django.db import transaction
from octocat.functions import copy_project_v2, create_project_v2, get_organization_id

from ..models import KippoProject

logger = logging.getLogger(__name__)

LINK_FIELDS = ("github_project_html_url", "github_project_api_nodeid", "updated_by", "updated_datetime")


class GithubProjectAlreadyLinkedError(Exception):
    """The KippoProject already has a GitHub project URL set."""


class GithubProjectNotConfiguredError(Exception):
    """The project's organization has no GitHub organization name or access token."""


@dataclass(frozen=True)
class GithubProjectCreationResult:
    url: str
    node_id: str
    created_from_template: bool


def create_github_organization_project(kippo_project: KippoProject, user: KippoUser) -> GithubProjectCreationResult:
    """Create a ProjectsV2 in the project's GitHub organization and link it to ``kippo_project``.

    Copies the organization's ``default_github_project_template`` when set; otherwise creates a blank project.
    The project title is ``kippo_project.name``.

    The project row is locked (``select_for_update``) from the "already linked" check through the save, so
    concurrent calls for the same project create one GitHub project: the later call waits, then gets
    ``GithubProjectAlreadyLinkedError``. Only the link fields are written, so a concurrent edit to other fields is kept.

    :raises GithubProjectAlreadyLinkedError: ``github_project_html_url`` is already set
    :raises GithubProjectNotConfiguredError: the organization lacks a GitHub organization name or access token
    :raises ghorgs.exceptions.GithubGraphQLError: the GitHub API call fails (including network errors and timeouts)
    """
    with transaction.atomic():
        locked = KippoProject.objects.select_for_update().select_related("organization").get(pk=kippo_project.pk)
        if locked.github_project_html_url:
            raise GithubProjectAlreadyLinkedError(f"{locked.name} already has GitHub Project set ({locked.github_project_html_url})")

        organization = locked.organization
        githubaccesstoken = getattr(organization, "githubaccesstoken", None)
        if not organization.github_organization_name or not githubaccesstoken or not githubaccesstoken.token:
            raise GithubProjectNotConfiguredError(f"Organization {organization.name} has no GitHub organization name or access token configured")

        token = githubaccesstoken.token
        org_id = get_organization_id(organization.github_organization_name, token)
        template_id = organization.default_github_project_template
        if template_id:
            logger.info(f"Creating ProjectsV2 from template {template_id} for {locked.name}")
            project_data = copy_project_v2(template_id, org_id, locked.name, token)
        else:
            logger.warning(f"No template configured for {organization.github_organization_name}, creating blank ProjectsV2 for {locked.name}")
            project_data = create_project_v2(org_id, locked.name, token)

        locked.github_project_html_url = project_data["url"]
        # ProjectsV2 uses GraphQL node IDs instead of REST API URLs
        locked.github_project_api_nodeid = project_data["id"]
        locked.updated_by = user
        locked.save(update_fields=list(LINK_FIELDS))

    for field in LINK_FIELDS:
        setattr(kippo_project, field, getattr(locked, field))
    logger.info(f"Created GitHub ProjectsV2: {project_data['url']}")
    return GithubProjectCreationResult(url=project_data["url"], node_id=project_data["id"], created_from_template=bool(template_id))
