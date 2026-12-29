import copy
import json
import logging
import os
from collections import Counter
from collections.abc import Generator
from typing import TYPE_CHECKING, Optional
from urllib.parse import unquote_plus

import requests
from accounts.models import KippoOrganization, KippoUser
from distutils.util import strtobool
from django.conf import settings
from django.utils import timezone
from ghorgs.exceptions import GithubGraphQLError
from ghorgs.managers import GithubOrganizationManager
from ghorgs.wrappers import GithubIssue
from tasks.exceptions import GithubPullRequestUrlError, GithubRepositoryUrlError, ProjectNotFoundError
from tasks.models import KippoTask
from tasks.periodic.tasks import OrganizationIssueProcessor
from zappa.asynchronous import task as zappa_task

if TYPE_CHECKING:
    from octocat.models import GithubWebhookEvent

logger = logging.getLogger(__name__)

KIPPO_TESTING = strtobool(os.getenv("KIPPO_TESTING", "False"))
THREE_MINUTES = 3 * 60


def get_repo_url_from_issuecomment_url(url: str) -> str:
    # https://api.github.com/repos/octocat/Hello-World/issues/comments/1
    if url.startswith("https://api.github.com"):
        # "https://api.github.com/repos/octocat/Hello-World/issues/comments/1"
        repo_url = url.rsplit("/", 3)[0]
    elif url.startswith("https://github.com"):
        # "https://github.com/octocat/Hello-World/issues/1347#issuecomment-1"
        repo_url = url.rsplit("/", 2)[0]
    return repo_url


def queue_incoming_webhook_event(organization: KippoOrganization, event_type: str, event: dict) -> "GithubWebhookEvent":  # noqa: F821
    """Queue an incoming GitHub webhook event for processing."""
    from .models import GithubWebhookEvent

    webhook_event = GithubWebhookEvent(organization=organization, event_type=event_type, event=event)
    webhook_event.save()
    logger.debug(f" -- webhookevent created: {event_type}:{event['action']}")

    return webhook_event


def get_kippomilestone_from_github_issue(issue: GithubIssue, organization: KippoOrganization) -> Optional["KippoMilestone"]:  # noqa: F821
    from .models import GithubMilestone, GithubRepository

    milestone = None
    if issue.milestone:
        try:
            github_milestone = GithubMilestone.objects.get(html_url=issue.milestone.html_url)
            if github_milestone.milestone:
                milestone = github_milestone.milestone
                if milestone.title != issue.milestone.title:
                    milestone.title = issue.milestone.title
        except GithubMilestone.DoesNotExist:
            logger.warning(f"GithubMilestone.DoesNotExist, html_url={issue.milestone.html_url}")
            # try to find related existing github repository
            try:
                repository = GithubRepository.objects.get(organization=organization, api_url=issue.repository_url)
                logger.info(f"Creating GithubMilestone({issue.milestone.html_url})...")
                # create GithubMilestone
                github_milestone = GithubMilestone(
                    repository=repository, number=issue.milestone.number, api_url=issue.milestone.url, html_url=issue.milestone.html_url
                )
                github_milestone.save()
            except GithubRepository.DoesNotExist:
                logger.warning(f"respository({issue.repository_url}) not found for issue: {issue.html_url}")
    return milestone


@zappa_task
def process_webhookevent_ids(webhookevent_ids: list[str]) -> Counter:
    from .models import GithubWebhookEvent

    logger.info(f"Processing GithubWebhookEvent(s): {webhookevent_ids}")
    webhookevents_for_update = GithubWebhookEvent.objects.filter(id__in=webhookevent_ids)
    webhookevents = copy.copy(webhookevents_for_update)
    webhookevents_for_update.update(state="processing")

    processor = GithubWebhookProcessor()
    processed_counts = processor.process_webhook_events(webhookevents)
    return processed_counts


class GithubWebhookProcessor:
    def __init__(self) -> None:
        self.organization_issue_processors = {}
        self.github_manager_kippouser = KippoUser.objects.get(username=settings.GITHUB_MANAGER_USERNAME)

    def get_organization_issue_processor(self, organization: KippoOrganization) -> OrganizationIssueProcessor:
        org_id = organization.id
        processor = self.organization_issue_processors.get(org_id, None)
        if not processor:
            processor = OrganizationIssueProcessor(organization=organization, status_effort_date=timezone.localdate())
            self.organization_issue_processors[org_id] = processor
        return processor

    @staticmethod
    def _load_event_to_githubissue(event: dict) -> GithubIssue:
        """Convert a given Issue event to a ghorgs.wrappers.GithubIssue"""
        # clean quoted data
        unquote_keys = ("body", "title")
        for key in unquote_keys:
            if key in event["issue"] and event["issue"][key] is not None:
                event["issue"][key] = unquote_plus(event["issue"][key])
        issue_json = json.dumps(event["issue"])

        # GithubIssue.from_dict() alone does not perform nested conversion, using json
        issue = json.loads(issue_json, object_hook=GithubIssue.from_dict)
        return issue

    def _process_issues_event(self, webhookevent: "GithubWebhookEvent") -> str:  # noqa: F821
        from projects.models import KippoProject

        assert webhookevent.event_type == "issues"
        githubissue = self._load_event_to_githubissue(webhookevent.event)
        repository_api_url = githubissue.repository_url
        # get related kippo project
        # -- get project with existing task
        candidate_projects = {
            p.name: p
            for p in KippoProject.objects.filter(organization=webhookevent.organization, kippotask_project__github_issue_api_url=githubissue.url)
        }
        if not candidate_projects:
            logger.warning(
                f"No exact match found for github_issue_api_url={githubissue.url}, finding projects by repository_api_url={repository_api_url}"
            )
            candidate_projects = {
                p.name: p
                for p in KippoProject.objects.filter(
                    organization=webhookevent.organization, kippotask_project__github_issue_api_url__startswith=repository_api_url
                )
            }

        logger.debug(f"len(candidate_projects)={candidate_projects}")
        if len(candidate_projects) > 1:
            logger.warning(f"More than 1 KippoProject found for Issue.repository_url={repository_api_url}: {list(candidate_projects)}")
        elif len(candidate_projects) <= 0:
            raise ProjectNotFoundError(f"KippoProject NOT found for Issue.repository_url={repository_api_url}: {list(candidate_projects)}")

        # only process if KippoTask already exists for GithubIssue
        # --> Introduced to avoid issue where multiple tasks were created for all available projects
        if KippoTask.objects.filter(project__organization=webhookevent.organization, github_issue_html_url=githubissue.html_url).exists():
            result = "error"
            issue_processor = self.get_organization_issue_processor(webhookevent.organization)
            for project_name, project in candidate_projects.items():
                try:
                    is_new_task, new_taskstatus_entries, updated_taskstatus_entries = issue_processor.process(project, githubissue)
                    result = "processed"
                    logger.info(f"project_name={project_name}, is_new_task={is_new_task}")
                except GithubPullRequestUrlError as e:
                    logger.exception(e.args)
                    result = "ignore"
                    break
                except GithubRepositoryUrlError:
                    logger.exception("GithubRepositoryUrlError")
                    result = "error"
                    break
        else:
            logger.info(f"Related KippoTask does not exist ({githubissue.html_url}) ignoring.")
            result = "ignore"
        return result

    def _process_issuecomment_event(self, webhookevent: "GithubWebhookEvent") -> str:  # noqa: F821
        from projects.models import KippoProject

        assert webhookevent.event_type == "issue_comment"
        githubissue = self._load_event_to_githubissue(webhookevent.event)

        # populate GithubIssue.latest_comment* fields before processing
        # -- This enables kippo to process the GithubIssue through the standard processor
        comment = webhookevent.event["comment"]
        githubissue.latest_comment_body = unquote_plus(comment["body"])
        githubissue.latest_comment_created_by = comment["user"]["login"]
        githubissue.latest_comment_created_at = comment["created_at"]

        issue_api_url = comment["url"]
        issue_html_url = comment["html_url"]

        repo_api_url = get_repo_url_from_issuecomment_url(issue_api_url)
        repo_html_url = get_repo_url_from_issuecomment_url(issue_html_url)
        repo_name = repo_html_url.split("/")[-1]

        issue_processor = self.get_organization_issue_processor(webhookevent.organization)
        # creates GithubRepository for Kippo Management if it doesn't exist
        issue_processor.get_githubrepository(repo_name, api_url=repo_api_url, html_url=repo_html_url)

        # get related kippo project
        # -- NOTE: Currently a GithubIssue may only be assigned to 1 Project
        repository_api_url = githubissue.repository_url
        candidate_projects = {
            p.name: p
            for p in KippoProject.objects.filter(
                organization=webhookevent.organization, kippotask_project__github_issue_api_url__startswith=repository_api_url
            )
        }
        if len(candidate_projects) > 1:
            logger.debug(f"len(candidate_projects)={candidate_projects}")
            logger.warning(f"More than 1 KippoProject found for Issue.repository_url={repository_api_url}: {list(candidate_projects.keys())}")
        elif len(candidate_projects) <= 0:
            raise ProjectNotFoundError(f"KippoProject NOT found for Issue.repository_url={repository_api_url}: {list(candidate_projects)}")

        result = "error"
        for project in candidate_projects.values():
            try:
                issue_processor.process(project, githubissue)
                result = "processed"
            except GithubPullRequestUrlError as e:
                logger.warning(e.args)
                result = "ignore"
                break
            except GithubRepositoryUrlError:
                logger.exception("GithubRepositoryUrlError")
                result = "error"
                break

        return result

    def _get_events(self) -> Generator:
        from .models import GithubWebhookEvent

        # process event_types in the following order
        # NOTE: "project_card" events are for Classic Projects (deprecated), no longer processed
        event_types_to_process = ("issues", "issue_comment")
        for event_type in event_types_to_process:
            unprocessed_events_for_update = GithubWebhookEvent.objects.filter(state="unprocessed", event_type=event_type).order_by("created_datetime")
            unprocessed_events = copy.copy(unprocessed_events_for_update)
            unprocessed_events_for_update.update(state="processing")
            if event_type == "issues":
                # make sure "opened" action events are processed first
                other_actions = []
                for e in unprocessed_events:
                    if e.event["action"] == "opened":
                        yield e
                    else:
                        other_actions.append(e)
                for e in other_actions:
                    yield e
            else:
                yield from unprocessed_events

    def process_webhook_events(self, webhookevents: list["GithubWebhookEvent"] | None = None) -> Counter:  # noqa: F821
        processed_events = Counter()

        if not webhookevents:
            unprocessed_events = self._get_events()
        else:
            unprocessed_events = webhookevents

        eventtype_method_mapping = {
            "issues": self._process_issues_event,
            "issue_comment": self._process_issuecomment_event,
        }

        for webhookevent in unprocessed_events:
            eventtype_processing_method = eventtype_method_mapping[webhookevent.event_type]
            try:
                result_state = eventtype_processing_method(webhookevent)
            except ProjectNotFoundError as e:
                logger.exception(f"ProjectNotFoundError (ignoring): {e.args}")
                result_state = "ignore"
                webhookevent.event["kippoerror"] = "No related project found for task!"
            except Exception:
                # e.g. the token of its organization is invalid: try this event again in the next run, and go on with the others
                logger.exception(f"webhook event ({webhookevent}) failed for ({webhookevent.organization.name}), continuing with the next")
                result_state = "unprocessed"
            logger.debug(f"result_state={result_state}")
            webhookevent.state = result_state
            webhookevent.save()
            processed_events[webhookevent.event_type] += 1
        return processed_events


@zappa_task
def update_repository_labels(
    github_orgainization_name: str, token: str, repository_name: str, label_definitions: tuple[dict[str, str]], delete: bool = False
):
    deleted_labels = []
    created_labels = []
    github_manager = GithubOrganizationManager(organization=github_orgainization_name, token=token)
    repository_name_filter = (repository_name,)
    logger.debug(f"repository_name_filter: {repository_name_filter}")
    for ghorgs_repository in github_manager.repositories(names=repository_name_filter):
        existing_label_names = [label["name"] for label in ghorgs_repository.labels]

        # TODO: review returned label name values here, found:
        # [ERROR] TypeError: unhashable type: 'dict'
        # -- label["name"] is likely a dict, not a string
        logger.debug(f"existing_label_names={existing_label_names}")

        # get label definitions
        for label_definition in label_definitions:
            ghorgs_repository.create_label(label_definition["name"], label_definition["description"], label_definition["color"])
            created_labels.append(label_definition)

        if delete:
            undefined_label_names = set(existing_label_names) - set(created_labels)
            for label_name in undefined_label_names:
                ghorgs_repository.delete_label(label_name)
                deleted_labels.append(label_name)
    logger.info(f"{github_orgainization_name} ({repository_name}) created: {created_labels}")
    logger.info(f"{github_orgainization_name} ({repository_name}) deleted: {deleted_labels}")


# ProjectsV2 GraphQL functions for GitHub organization project creation
# These functions use the new ProjectsV2 API (replacing deprecated Projects Classic)


GITHUB_GRAPHQL_API_URL = "https://api.github.com/graphql"
GITHUB_GRAPHQL_TIMEOUT_SECONDS = 10


def run_graphql_request(query: str, token: str, raise_on_error: bool = False) -> dict:
    """
    Run a GraphQL query against the GitHub GraphQL API.

    Same contract as ``ghorgs.functions.run_graphql_request``, plus a request timeout, and network errors
    raised as ``GithubGraphQLError``. The query text is kept out of the error message.

    :raises GithubGraphQLError: network error, non-200 response, or (with raise_on_error) a response without data
    """
    try:
        response = requests.post(
            GITHUB_GRAPHQL_API_URL, json={"query": query}, headers={"Authorization": f"token {token}"}, timeout=GITHUB_GRAPHQL_TIMEOUT_SECONDS
        )
    except requests.RequestException as exc:
        raise GithubGraphQLError(f"GitHub GraphQL request failed: {exc.__class__.__name__}: {exc}") from exc
    if response.status_code != 200:  # noqa: PLR2004
        raise GithubGraphQLError(f"GitHub GraphQL request returned status {response.status_code}")
    result = response.json()
    if raise_on_error and ("data" not in result or (not result["data"] and result.get("errors"))):
        raise GithubGraphQLError(result.get("errors"))
    return result


def _graphql_payload(result: dict, field: str) -> dict:
    """Return ``result["data"][field]``; raise when GitHub returned null for it (e.g. a rejected mutation)."""
    payload = (result.get("data") or {}).get(field)
    if payload is None:
        raise GithubGraphQLError(result.get("errors") or f"GitHub GraphQL response has no {field}")
    return payload


def _escape_graphql_string(value: str) -> str:
    """
    Escape a string for safe inclusion in GraphQL queries.

    Escapes backslashes, double quotes, newlines, carriage returns, tabs,
    and other control characters per GraphQL spec.

    :param value: The string to escape
    :return: Escaped string safe for GraphQL
    """
    # Order matters: escape backslashes first
    value = value.replace("\\", "\\\\")
    value = value.replace('"', '\\"')
    value = value.replace("\n", "\\n")
    value = value.replace("\r", "\\r")
    value = value.replace("\t", "\\t")
    value = value.replace("\b", "\\b")
    value = value.replace("\f", "\\f")
    return value


def get_organization_id(org_name: str, token: str) -> str:
    """
    Query organization node ID required for ProjectsV2 mutations.

    :param org_name: GitHub organization login name
    :param token: GitHub access token
    :return: Organization node ID (e.g., "O_kgDOBxxxxxx")
    :raises GithubGraphQLError: If the query fails or organization not found
    """
    # The ghorgs library uses string interpolation for GraphQL queries
    query = f"""
    {{
      organization(login: "{org_name}") {{
        id
      }}
    }}
    """
    result = run_graphql_request(query, token, raise_on_error=True)
    return _graphql_payload(result, "organization")["id"]


def get_organization_projects_v2(org_name: str, token: str, templates_only: bool = True) -> list[dict]:
    """
    List available ProjectsV2 in organization.

    :param org_name: GitHub organization login name
    :param token: GitHub access token
    :param templates_only: If True, only return projects marked as templates (default: True)
    :return: List of project dicts with keys: id, title, url, number, template
    :raises GithubGraphQLError: If the query fails
    """
    query = f"""
    {{
      organization(login: "{org_name}") {{
        projectsV2(first: 50) {{
          nodes {{
            id
            title
            url
            number
            template
          }}
        }}
      }}
    }}
    """
    result = run_graphql_request(query, token, raise_on_error=True)
    projects = _graphql_payload(result, "organization")["projectsV2"]["nodes"]
    if templates_only:
        projects = [p for p in projects if p.get("template")]
    return projects


def copy_project_v2(template_id: str, owner_id: str, title: str, token: str) -> dict:
    """
    Create new ProjectsV2 by copying a template.

    :param template_id: Node ID of the template project to copy
    :param owner_id: Node ID of the organization that will own the new project
    :param title: Title for the new project
    :param token: GitHub access token
    :return: Dict with keys: id, title, url, number
    :raises GithubGraphQLError: If the mutation fails
    """
    escaped_title = _escape_graphql_string(title)
    mutation = f"""
    mutation {{
      copyProjectV2(input: {{
        projectId: "{template_id}"
        ownerId: "{owner_id}"
        title: "{escaped_title}"
        includeDraftIssues: false
      }}) {{
        projectV2 {{
          id
          title
          url
          number
        }}
      }}
    }}
    """
    result = run_graphql_request(mutation, token, raise_on_error=True)
    return _graphql_payload(result, "copyProjectV2")["projectV2"]


def create_project_v2(owner_id: str, title: str, token: str) -> dict:
    """
    Create blank ProjectsV2 (fallback if no template configured).

    :param owner_id: Node ID of the organization that will own the new project
    :param title: Title for the new project
    :param token: GitHub access token
    :return: Dict with keys: id, title, url, number
    :raises GithubGraphQLError: If the mutation fails
    """
    escaped_title = _escape_graphql_string(title)
    mutation = f"""
    mutation {{
      createProjectV2(input: {{
        ownerId: "{owner_id}"
        title: "{escaped_title}"
      }}) {{
        projectV2 {{
          id
          title
          url
          number
        }}
      }}
    }}
    """
    result = run_graphql_request(mutation, token, raise_on_error=True)
    return _graphql_payload(result, "createProjectV2")["projectV2"]
