"""Create the GitHub organization project (ProjectsV2) linked to a KippoProject.

Shared by the admin action and the ``POST /api/projects/{id}/github-project/`` endpoint.
"""

import logging
from dataclasses import dataclass

from octocat.functions import copy_project_v2, create_project_v2, get_organization_id

from ..models import KippoProject

logger = logging.getLogger(__name__)


class GithubProjectAlreadyLinkedError(Exception):
    """The KippoProject already has a GitHub project URL set."""


class GithubProjectNotConfiguredError(Exception):
    """The project's organization has no GitHub organization name or access token."""


@dataclass(frozen=True)
class GithubProjectCreationResult:
    url: str
    node_id: str
    created_from_template: bool


def create_github_organization_project(kippo_project: KippoProject) -> GithubProjectCreationResult:
    """Create a ProjectsV2 in the project's GitHub organization and link it to ``kippo_project``.

    Copies the organization's ``default_github_project_template`` when set; otherwise creates a blank project.
    The project title is ``kippo_project.name``.

    :raises GithubProjectAlreadyLinkedError: ``github_project_html_url`` is already set
    :raises GithubProjectNotConfiguredError: the organization lacks a GitHub organization name or access token
    :raises ghorgs.exceptions.GithubGraphQLError: the GitHub API call fails
    """
    if kippo_project.github_project_html_url:
        raise GithubProjectAlreadyLinkedError(f"{kippo_project.name} already has GitHub Project set ({kippo_project.github_project_html_url})")

    organization = kippo_project.organization
    githubaccesstoken = getattr(organization, "githubaccesstoken", None)
    if not organization.github_organization_name or not githubaccesstoken or not githubaccesstoken.token:
        raise GithubProjectNotConfiguredError(f"Organization {organization.name} has no GitHub organization name or access token configured")

    token = githubaccesstoken.token
    org_id = get_organization_id(organization.github_organization_name, token)
    template_id = organization.default_github_project_template
    if template_id:
        logger.info(f"Creating ProjectsV2 from template {template_id} for {kippo_project.name}")
        project_data = copy_project_v2(template_id, org_id, kippo_project.name, token)
    else:
        logger.warning(f"No template configured for {organization.github_organization_name}, creating blank ProjectsV2 for {kippo_project.name}")
        project_data = create_project_v2(org_id, kippo_project.name, token)

    kippo_project.github_project_html_url = project_data["url"]
    # ProjectsV2 uses GraphQL node IDs instead of REST API URLs
    kippo_project.github_project_api_nodeid = project_data["id"]
    kippo_project.save()
    logger.info(f"Created GitHub ProjectsV2: {project_data['url']}")
    return GithubProjectCreationResult(url=project_data["url"], node_id=project_data["id"], created_from_template=bool(template_id))
