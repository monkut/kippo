import datetime
import logging
import uuid
from http import HTTPStatus
from typing import Any

from accounts.models import KippoUser
from commons.functions import is_uuid
from commons.viewsets import OrganizationFilterMixin, organization_ids_for_user, scope_to_user_organizations, user_can_access_organization
from django.conf import settings
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from django.db.models import Exists, OuterRef, Prefetch, Q, QuerySet, Sum
from django.db.models.deletion import ProtectedError
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.dateparse import parse_date, parse_datetime
from django.utils.translation import gettext_lazy as _
from drf_spectacular.utils import OpenApiParameter, OpenApiResponse, extend_schema, inline_serializer
from ghorgs.exceptions import GithubGraphQLError
from rest_framework import mixins, serializers, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.request import Request
from rest_framework.response import Response

from .definitions import SkipReason
from .exceptions import ProjectStartDateRequiredError
from .models import (
    KippoProject,
    KippoProjectBillingEntry,
    KippoProjectContract,
    KippoProjectOrganizationCategory,
    KippoProjectPhaseConfidenceChange,
    KippoProjectStatus,
    KippoProjectUserStatisfactionResult,
    ProjectAssignmentRate,
    ProjectMonthlyAssignment,
    ProjectMonthlyCost,
    ProjectParticipant,
    ProjectWeeklyEffort,
    ProjectWeeklyEffortUnlock,
    participant_period_error,
)
from .permissions import (
    IsSuperuserOrOrgMemberForCategory,
    IsSuperuserOrOwnOrgReadUpdateCreate,
    IsSuperuserOrReadUpdateCreateOwn,
    IsSuperuserOrReadUpdateCreateOwnCreatedBy,
)
from .serializers import (
    BillingListEntrySerializer,
    KippoProjectBillingEntrySerializer,
    KippoProjectContractSerializer,
    KippoProjectOrganizationCategorySerializer,
    KippoProjectSerializer,
    KippoProjectStatusCommentSerializer,
    KippoProjectSummarySerializer,
    KippoProjectUserStatisfactionResultSerializer,
    OrganizationMemberSerializer,
    ProjectAssignmentRateSerializer,
    ProjectEffortSeriesSerializer,
    ProjectMonthlyAssignmentSerializer,
    ProjectMonthlyCostSerializer,
    ProjectMonthlyCostSummarySerializer,
    ProjectParticipantCreateSerializer,
    ProjectParticipantResponseSerializer,
    ProjectParticipantSerializer,
    ProjectWeeklyEffortSerializer,
    ProjectWeeklyEffortUnlockSerializer,
    build_project_batch_context,
)
from .services.autoassign import auto_create_future_assignments
from .services.forecast import ProjectAssignmentForecastManager
from .services.github_project import GithubProjectAlreadyLinkedError, GithubProjectNotConfiguredError, create_github_organization_project
from .services.participants import create_remaining_assignments
from .services.progress import holidays_by_organization, project_effort_series

logger = logging.getLogger(__name__)


class KippoProjectOrganizationCategoryViewSet(viewsets.ModelViewSet):
    """
    Selectable project categories (kippo#43 read; kippo#48 org-PM management).

    Backs the kippo-ui project create/edit form category picker (read) and the org category
    management screen (write).

    **Organization Scoping (copy-on-create, kippo#49):**
    - Regular users see only the categories owned by organizations they belong to. Global
      (organization=null) rows are the seed template and are NOT listed for members.
    - Superusers see all categories (including the global template).

    **Filtering:**
    - organization: UUID filter — narrows to that organization's own categories (intersected with
      the user's memberships).

    **Permissions:**
    - Read (GET): Authenticated users (organization-scoped for regular users).
    - Write (POST/PUT/PATCH/DELETE) on an org-scoped category: superuser or any member of that
      organization. Global template rows are superuser-only. See ``IsSuperuserOrOrgMemberForCategory``.
    """

    serializer_class = KippoProjectOrganizationCategorySerializer
    permission_classes = [IsSuperuserOrOrgMemberForCategory]
    queryset = KippoProjectOrganizationCategory.objects.all().order_by("sort_order", "label")

    @extend_schema(
        parameters=[
            OpenApiParameter(
                name="organization", description="Filter by organization UUID (that organization's own categories)", required=False, type=str
            ),
            OpenApiParameter(
                name="include_inactive",
                description="Include inactive (is_active=false) categories in the list (management view). Default false.",
                required=False,
                type=bool,
            ),
        ]
    )
    def list(self, request: Request, *args: Any, **kwargs: Any) -> Response:  # noqa: ANN401
        return super().list(request, *args, **kwargs)

    def perform_create(self, serializer: KippoProjectOrganizationCategorySerializer) -> None:
        serializer.save(created_by=self.request.user, updated_by=self.request.user)

    def perform_update(self, serializer: KippoProjectOrganizationCategorySerializer) -> None:
        serializer.save(updated_by=self.request.user)

    def destroy(self, request: Request, *args: Any, **kwargs: Any) -> Response:  # noqa: ANN401
        # category is referenced by KippoProject.category (on_delete=PROTECT); a hard delete of an
        # in-use category would raise ProtectedError -> 500. Surface a 409 with guidance to
        # deactivate (is_active=False) instead.
        try:
            return super().destroy(request, *args, **kwargs)
        except ProtectedError:
            return Response(
                {"detail": _("This category is assigned to one or more projects and cannot be deleted. Set it inactive (is_active=false) instead.")},
                status=HTTPStatus.CONFLICT.value,
            )

    def get_queryset(self):
        """The user's organizations' own categories; superusers see all (including the global template).

        Under copy-on-create (kippo#49) globals are not inherited/listed for members — each org owns
        its copy of the default set. Inactive rows are hidden from the default list (the picker only
        wants active categories) but included for detail actions (retrieve/update/destroy) and for
        the list when ``include_inactive=true`` — so a member can see and reactivate a category they
        deactivated.
        """
        queryset = super().get_queryset()
        include_inactive = self.action != "list" or self.request.query_params.get("include_inactive", "").lower() in ("true", "1")
        if not include_inactive:
            queryset = queryset.filter(is_active=True)
        user = self.request.user
        organization = self.request.query_params.get("organization", None)

        if user.is_superuser:
            if organization:
                queryset = queryset.filter(organization=organization)
            return queryset

        user_organizations = organization_ids_for_user(user)
        if organization and organization in {str(org_id) for org_id in user_organizations}:
            return queryset.filter(organization=organization)
        return queryset.filter(organization__in=user_organizations)


PROJECT_LIST_PARAMETERS = [
    OpenApiParameter(
        name="is_active",
        description="Filter by active status (display_as_active field)",
        required=False,
        type=bool,
    ),
    OpenApiParameter(
        name="phase",
        description=(
            "Filter by phase key. Repeatable — pass the parameter once per phase "
            "(e.g. ?phase=verbal-order&phase=under-contract) to match the admin's "
            "multi-select フェーズ filter. Unknown keys match nothing."
        ),
        required=False,
        many=True,
        type=str,
    ),
    OpenApiParameter(
        name="category",
        description="Filter by category (exact match on the KippoProject.category value, e.g. 'PAO')",
        required=False,
        type=str,
    ),
    OpenApiParameter(
        name="exclude_category",
        description="Exclude projects whose category key matches this value (e.g. 'non-project').",
        required=False,
        type=str,
    ),
    OpenApiParameter(
        name="search",
        description="Case-insensitive substring match on the project name (for name-search pickers).",
        required=False,
        type=str,
    ),
    OpenApiParameter(
        name="customer",
        description="Filter by customer UUID (exact match on KippoProject.customer).",
        required=False,
        type=str,
    ),
    OpenApiParameter(
        name="open_on_or_after",
        description=(
            "YYYY-MM-DD. Only projects open on or after this date: not closed, or closed on/after it (JST). "
            "E.g. a week's start date gives every project that was open during that week."
        ),
        required=False,
        type=str,
    ),
]


class KippoProjectViewSet(OrganizationFilterMixin, viewsets.ModelViewSet):
    """
    ViewSet for KippoProject model.

    **Organization Scoping:**
    - Regular users can only access projects from organizations they belong to
    - If a user belongs to multiple organizations, they can access projects from ALL of them
    - Superusers can access projects from all organizations

    **Filtering:**
    - is_active: Filter by display_as_active field (true/false)
    - phase: Include only the given phase key(s); repeatable, e.g. ?phase=verbal-order&phase=under-contract
    - category: Include only the given category key (exact match)
    - exclude_category: Exclude the given category key (exact match), e.g. drop non-project rows
    - open_on_or_after: YYYY-MM-DD; not closed, or closed on/after the date (JST)

    **summary/:** the same filters and scoping with a slim serializer (KippoProjectSummarySerializer) for pickers.

    **Permissions:**
    - Read (GET): Authenticated users (organization-scoped for regular users)
    - Create (POST): Authenticated users for orgs they belong to; superusers any org
    - Update (PUT/PATCH): Authenticated users for projects in orgs they belong to; superusers any project
    - Delete (DELETE): Superusers only
    """

    serializer_class = KippoProjectSerializer
    permission_classes = [IsSuperuserOrOwnOrgReadUpdateCreate]
    queryset = (
        KippoProject.objects.all()
        # contract (OneToOne) is select_related; its billing_entries back the list's billing_types /
        # contract_amount / total_revenue derived fields (kippo#39 / T14) — fetched to avoid N+1.
        .select_related("organization", "project_manager", "customer", "category", "contract")
        .prefetch_related(
            "github_repositories",
            "contract__billing_entries",
            # assignment_rates backs the serializer's get_assignment_rates (per-role rates).
            "assignment_rates",
            # newest-first statuses feed get_latest_comment without a per-row .latest() query;
            # created_by is select_related for the comment author display name.
            Prefetch(
                "kippoprojectstatus_set",
                queryset=KippoProjectStatus.objects.select_related("created_by").order_by("-created_datetime"),
                to_attr="_prefetched_latest_statuses",
            ),
        )
        .order_by("-created_datetime")
    )

    def perform_create(self, serializer: KippoProjectSerializer) -> None:
        serializer.save(created_by=self.request.user, updated_by=self.request.user)

    def perform_update(self, serializer: KippoProjectSerializer) -> None:
        serializer.save(updated_by=self.request.user)

    @extend_schema(parameters=PROJECT_LIST_PARAMETERS)
    def list(self, request: Request, *args: Any, **kwargs: Any) -> Response:  # noqa: ANN401
        # Precompute per-page batch data (effort aggregate, survey completions, org holidays) once
        # and expose it through the serializer context so the per-project derived fields do not each
        # re-query. Mirrors ModelViewSet.list() but with the batch-context hook.
        queryset = self.filter_queryset(self.get_queryset())
        page = self.paginate_queryset(queryset)
        if page is not None:
            self._list_batch_context = build_project_batch_context(page)
            serializer = self.get_serializer(page, many=True)
            return self.get_paginated_response(serializer.data)
        objects = list(queryset)
        self._list_batch_context = build_project_batch_context(objects)
        serializer = self.get_serializer(objects, many=True)
        return Response(serializer.data)

    def get_serializer_context(self) -> dict:
        context = super().get_serializer_context()
        batch = getattr(self, "_list_batch_context", None)
        if batch:
            context.update(batch)
        return context

    def get_queryset(self):
        """Filter queryset based on query parameters and user's organization membership.

        Superusers can access all projects. Regular users can only access projects
        in organizations they belong to.
        """
        if self.action == "effort_series":
            # contract / assignment_rates back allocated_effort_hours (納品/固定 estimate) without a per-row query.
            queryset = KippoProject.objects.select_related("organization", "contract").prefetch_related("assignment_rates")
            return self._apply_list_filters(self.filter_by_organization(queryset))

        if self.action == "summary":
            # Pickers: no prefetch, annotation or batch context — only the summary serializer's columns.
            queryset = (
                KippoProject.objects.select_related("customer", "category")
                .only(*KippoProjectSummarySerializer.queryset_only)
                .order_by("-created_datetime", "id")
            )
            return self._apply_list_filters(self.filter_by_organization(queryset))

        queryset = super().get_queryset()

        # Annotate has_requirements via an Exists subquery instead of a per-row .exists() in the serializer.
        from requirements.models import ProjectProblemDefinition

        queryset = queryset.annotate(has_requirements_annotated=Exists(ProjectProblemDefinition.objects.filter(project=OuterRef("pk"))))

        # フェーズ / 確度 change log for the serializer's phase_confidence_changes (kippo#79), with
        # changed_by for the author fields. Read actions only: update() clears the prefetch cache
        # (the serializer then re-reads the log, so a PATCH response includes the change it made),
        # and the other actions do not serialize the project.
        if self.action in ("list", "retrieve"):
            queryset = queryset.prefetch_related(
                Prefetch("phase_confidence_changes", queryset=KippoProjectPhaseConfidenceChange.objects.select_related("changed_by"))
            )

        # Filter by user's organization memberships (skip for superusers)
        queryset = self.filter_by_organization(queryset)
        return self._apply_list_filters(queryset)

    def _apply_list_filters(self, queryset: QuerySet) -> QuerySet:
        """The query-parameter filters shared by the list, summary and other actions."""
        # Filter by is_active parameter
        # When is_active=true, return only projects that are:
        # - display_as_active=True AND is_closed=False
        # When is_active=false, return only projects with display_as_active=False
        is_active = self.request.query_params.get("is_active", None)
        if is_active is not None:
            is_active_bool = is_active.lower() in ["true", "1", "yes"]
            queryset = queryset.filter(display_as_active=is_active_bool)
            if is_active_bool:
                queryset = queryset.filter(is_closed=False)

        # Filter by phase — repeatable, mirroring the admin's PhaseMultiSelectListFilter so a client
        # can request the same in-flight set (DEFAULT_ACTIVE_PROJECT_PHASES) the active-project
        # changelist shows by default. Empty values are dropped so `?phase=` is a no-op rather than
        # a filter that matches nothing.
        phases = [phase for phase in self.request.query_params.getlist("phase") if phase]
        if phases:
            queryset = queryset.filter(phase__in=phases)

        # Filter by category (exact match on the KippoProject.category key)
        category = self.request.query_params.get("category", None)
        if category is not None:
            queryset = queryset.filter(category__key=category)

        # Exclude by category (exact match) — lets clients drop e.g. non-project rows server-side.
        exclude_category = self.request.query_params.get("exclude_category", None)
        if exclude_category is not None:
            queryset = queryset.exclude(category__key=exclude_category)

        # Case-insensitive name substring search (powers name-search pickers, e.g. parent_project).
        search = self.request.query_params.get("search", None)
        if search:
            queryset = queryset.filter(name__icontains=search)

        # Filter by customer (exact match on the customer UUID) — efficient FK lookup; lets the
        # parent_project picker scope candidates to the project's customer server-side.
        customer = self.request.query_params.get("customer", None)
        if customer:
            queryset = queryset.filter(customer=customer)

        # Open on or after a date: not closed, or closed on/after it. closed_datetime__date resolves in
        # settings.TIME_ZONE (JST), the date kippo-ui compares a week start against (kippo#89).
        open_on_or_after = self.request.query_params.get("open_on_or_after", None)
        if open_on_or_after:
            try:
                open_date = parse_date(open_on_or_after)
            except ValueError:  # well formed but not a real date, e.g. 2026-02-30
                open_date = None
            if open_date is None:
                raise ValidationError({"open_on_or_after": _("Use the YYYY-MM-DD format.")})
            queryset = queryset.filter(Q(is_closed=False) | Q(closed_datetime__date__gte=open_date))

        return queryset

    @extend_schema(parameters=PROJECT_LIST_PARAMETERS, responses=KippoProjectSummarySerializer(many=True))
    @action(detail=False, methods=["get"], url_path="summary", serializer_class=KippoProjectSummarySerializer)
    def summary(self, request: Request) -> Response:
        """Slim, paginated project list for pickers (kippo-ui weekly effort), kippo#89."""
        return mixins.ListModelMixin.list(self, request)

    @extend_schema(
        parameters=[
            *PROJECT_LIST_PARAMETERS,
            OpenApiParameter(
                name="month",
                description="YYYY-MM-DD; any day, snapped to the month start. The month the before / month-end values refer to.",
                required=True,
                type=str,
            ),
        ],
        responses=ProjectEffortSeriesSerializer(many=True),
    )
    @action(detail=False, methods=["get"], url_path="effort-series", pagination_class=None)
    def effort_series(self, request: Request) -> Response:
        """Month-by-month 稼働推移 (actual vs expected) series per project for the assignments matrix, kippo#106.

        The list filters and scoping apply. Not paginated: one row per project, built from one
        grouped ProjectWeeklyEffort query.
        """
        try:
            month = parse_date(request.query_params.get("month", ""))
        except ValueError:  # well formed but not a real date, e.g. 2026-02-30
            month = None
        if month is None:
            raise ValidationError({"month": _("Use the YYYY-MM-DD format.")})
        month_start = month.replace(day=1)

        projects = list(self.get_queryset())
        weekly_hours_by_project: dict = {}
        effort_rows = ProjectWeeklyEffort.objects.filter(project__in=projects).values("project_id", "week_start").annotate(week_hours=Sum("hours"))
        for row in effort_rows:
            weekly_hours_by_project.setdefault(row["project_id"], {})[row["week_start"]] = row["week_hours"] or 0
        holidays_by_org = holidays_by_organization(project.organization for project in projects)
        today = timezone.localdate()
        series = [
            project_effort_series(
                project,
                weekly_hours_by_project.get(project.id, {}),
                month_start,
                today,
                holidays=holidays_by_org[project.organization_id],
            )
            for project in projects
        ]
        return Response(ProjectEffortSeriesSerializer(series, many=True).data)

    @extend_schema(
        responses={
            HTTPStatus.OK: OpenApiResponse(
                response=inline_serializer(
                    name="ProjectForecastResponse",
                    fields={
                        "estimated_completion_date": serializers.DateField(
                            allow_null=True,
                            help_text="Day-precision completion date; null when the project has no future assignments to project from.",
                        ),
                        "delta_from_target_date_days": serializers.IntegerField(
                            allow_null=True,
                            help_text="Days between estimated_completion_date and target_date. Positive = behind target; negative = ahead.",
                        ),
                        "target_date": serializers.DateField(
                            allow_null=True,
                            help_text="Echo of project.target_date for client-side delta computation.",
                        ),
                    },
                ),
                description="Forecast payload — estimated completion date plus delta vs target_date.",
            ),
            HTTPStatus.BAD_REQUEST: OpenApiResponse(description="project.start_date is required to compute the forecast."),
        },
        description=(
            "Estimated completion date for the project, derived from logged effort + future "
            "ProjectMonthlyAssignment rows. Returns 400 if the project has no start_date set."
        ),
    )
    @action(detail=True, methods=["get"], url_path="forecast")
    def forecast(self, request: Request, pk: str | None = None) -> Response:  # noqa: ARG002
        project = self.get_object()
        try:
            result = ProjectAssignmentForecastManager(project).compute()
        except ProjectStartDateRequiredError as exc:
            return Response(
                {"detail": str(exc), "code": "project_start_date_required"},
                status=HTTPStatus.BAD_REQUEST,
            )
        return Response(result.model_dump(mode="json"))

    @extend_schema(
        responses={
            HTTPStatus.OK: OpenApiResponse(
                response=inline_serializer(
                    name="ProjectMembersResponse",
                    fields={"members": OrganizationMemberSerializer(many=True)},
                ),
                description="Members of the project's organization eligible for assignment.",
            ),
        },
        description=(
            "Active members of the project's organization. Lists every KippoUser with an "
            "OrganizationMembership in the project's org, filtered by KippoUser.is_active=True "
            "and OrganizationMembership.is_assignable=True (kippo#102). "
            "The org's (unassigned) placeholder user is excluded. "
            "Used by kippo-ui's add-assignment picker so day-zero projects can pick from anyone "
            "in the org rather than only users already on the project."
        ),
    )
    @action(detail=True, methods=["get"], url_path="members", permission_classes=[IsAuthenticated])
    def members(self, request: Request, pk: str | None = None) -> Response:  # noqa: ARG002
        project = self.get_object()
        members_qs = (
            KippoUser.objects.filter(
                is_active=True,
                organizationmembership__organization=project.organization,
                organizationmembership__is_assignable=True,  # same membership row as the organization filter
            )
            .exclude(username__startswith=settings.UNASSIGNED_USER_GITHUB_LOGIN_PREFIX)  # 組織の (unassigned) 番人ユーザは対象外
            .select_related()
            .prefetch_related("organizationmembership_set")
            .order_by("username")
            .distinct()
        )
        memberships_by_user = {m.user_id: m for m in project.organization.organizationmembership_set.filter(user__in=members_qs)}
        payload = [
            {
                "user_id": user.id,
                "username": user.username,
                "display_name": user.display_name.strip() or user.username,
                "github_login": user.github_login or "",
                "is_developer": memberships_by_user[user.id].is_developer if user.id in memberships_by_user else False,
                "is_project_manager": (memberships_by_user[user.id].is_project_manager if user.id in memberships_by_user else False),
            }
            for user in members_qs
        ]
        # Wrap in a named-key response so drf-spectacular doesn't auto-paginate the schema
        # (it does that for `OrganizationMemberSerializer(many=True)` on a ModelViewSet).
        # The picker only ever displays ~10s of users; pagination would be wasted complexity.
        return Response({"members": OrganizationMemberSerializer(payload, many=True).data})

    @extend_schema(
        request=None,
        responses={
            HTTPStatus.CREATED: OpenApiResponse(
                response=inline_serializer(
                    name="ProjectGithubProjectCreateResponse",
                    fields={
                        "github_project_html_url": serializers.URLField(),
                        "github_project_api_nodeid": serializers.CharField(),
                        "created_from_template": serializers.BooleanField(),
                    },
                ),
                description="GitHub organization project created and linked to the KippoProject.",
            ),
            HTTPStatus.BAD_REQUEST: OpenApiResponse(description="The organization has no GitHub organization name or access token configured."),
            HTTPStatus.CONFLICT: OpenApiResponse(description="The project already has a GitHub project (github_project_html_url is set)."),
            HTTPStatus.BAD_GATEWAY: OpenApiResponse(
                description="The GitHub API call failed. The response's error_id identifies the server log entry with the details."
            ),
        },
        description=(
            "Create a GitHub organization project (ProjectsV2) for the KippoProject in its organization's GitHub org, "
            "titled with the project name, and store its URL / node ID on the project. Copies the organization's "
            "default_github_project_template when set; otherwise creates a blank project. "
            "Available to members of the project's organization (others get 404)."
        ),
    )
    @action(detail=True, methods=["post"], url_path="github-project", permission_classes=[IsAuthenticated])
    def github_project(self, request: Request, pk: str | None = None) -> Response:  # noqa: ARG002
        project = self.get_object()
        try:
            result = create_github_organization_project(project, request.user)
        except GithubProjectAlreadyLinkedError as exc:
            return Response({"detail": str(exc), "code": "github_project_already_linked"}, status=HTTPStatus.CONFLICT)
        except GithubProjectNotConfiguredError as exc:
            return Response({"detail": str(exc), "code": "github_not_configured"}, status=HTTPStatus.BAD_REQUEST)
        except GithubGraphQLError:
            # Generic message to the client; error_id locates the full exception (GraphQL errors, traceback) in the server log.
            error_id = uuid.uuid4().hex[:12]
            logger.exception(f"github_project error_id={error_id} project={project.id} ({project.name}): GitHub project creation failed")
            return Response(
                {"detail": "GitHub API request failed.", "code": "github_api_error", "error_id": error_id},
                status=HTTPStatus.BAD_GATEWAY,
            )
        return Response(
            {
                "github_project_html_url": result.url,
                "github_project_api_nodeid": result.node_id,
                "created_from_template": result.created_from_template,
            },
            status=HTTPStatus.CREATED,
        )


class ProjectWeeklyEffortViewSet(OrganizationFilterMixin, viewsets.ModelViewSet):
    """
    ViewSet for ProjectWeeklyEffort model.

    **Organization Scoping:**
    - Regular users can only access weekly effort for projects in organizations they belong to
    - If a user belongs to multiple organizations, they can access efforts from ALL of them
    - Superusers can access weekly effort entries from all organizations

    **Filtering:**
    - project: Filter by project UUID
    - user: Filter by user ID
    - user_username: Filter by user's username (must match the logged-in user's username)
    - week_start_gte: Filter by week_start greater than or equal to date (YYYY-MM-DD)
    - week_start_lte: Filter by week_start less than or equal to date (YYYY-MM-DD)

    **Permissions:**
    - Read (GET): Authenticated users (organization-scoped for regular users)
    - Create (POST): Authenticated users (user is auto-set to current user)
    - Update (PUT/PATCH): Authenticated users (own entries only)
    - Delete (DELETE): Superusers only
    """

    serializer_class = ProjectWeeklyEffortSerializer
    permission_classes = [IsSuperuserOrReadUpdateCreateOwn]
    # id breaks ties within a week: many rows share a week_start, and without a total order a paginated read
    # can repeat or skip rows at page boundaries (kiconiaworks/kippo#93).
    queryset = ProjectWeeklyEffort.objects.all().select_related("project__organization", "user").order_by("-week_start", "id")

    def perform_create(self, serializer: ProjectWeeklyEffortSerializer) -> None:
        """Auto-set the user to the current authenticated user if not provided."""
        if serializer.validated_data.get("user") is None:
            serializer.save(user=self.request.user)
        else:
            serializer.save()

    @extend_schema(
        parameters=[
            OpenApiParameter(
                name="project",
                description="Filter by project UUID",
                required=False,
                type=str,
            ),
            OpenApiParameter(
                name="user",
                description="Filter by user ID",
                required=False,
                type=int,
            ),
            OpenApiParameter(
                name="user_username",
                description="Filter by user's username (must match logged-in user's username for non-superusers)",
                required=False,
                type=str,
            ),
            OpenApiParameter(
                name="week_start_gte",
                description="Filter by week_start >= date (YYYY-MM-DD format)",
                required=False,
                type=str,
            ),
            OpenApiParameter(
                name="week_start_lte",
                description="Filter by week_start <= date (YYYY-MM-DD format)",
                required=False,
                type=str,
            ),
        ]
    )
    def list(self, request: Request, *args: Any, **kwargs: Any) -> Response:  # noqa: ANN401
        return super().list(request, *args, **kwargs)

    def get_queryset(self):
        """Filter queryset based on query parameters and user's organization membership.

        Superusers can access all weekly effort entries. Regular users can only access
        entries for projects in organizations they belong to.
        """
        queryset = super().get_queryset()

        # Filter by user's organization memberships through project (skip for superusers)
        queryset = self.filter_by_organization(queryset, "project__organization")
        user = self.request.user

        # Filter by project parameter
        project_id = self.request.query_params.get("project", None)
        if project_id:
            queryset = queryset.filter(project__id=project_id)

        # Filter by user parameter
        user_id = self.request.query_params.get("user", None)
        if user_id:
            queryset = queryset.filter(user__id=user_id)

        # Filter by user_username parameter
        # Non-superusers can only filter by their own username
        user_username = self.request.query_params.get("user_username", None)
        if user_username:
            if not user.is_superuser and user_username != user.username:
                # Non-superusers can only query their own data
                queryset = queryset.none()
            else:
                queryset = queryset.filter(user__username=user_username)

        # Filter by week_start_gte parameter
        week_start_gte = self.request.query_params.get("week_start_gte", None)
        if week_start_gte:
            queryset = queryset.filter(week_start__gte=week_start_gte)

        # Filter by week_start_lte parameter
        week_start_lte = self.request.query_params.get("week_start_lte", None)
        if week_start_lte:
            queryset = queryset.filter(week_start__lte=week_start_lte)

        return queryset


class ProjectWeeklyEffortUnlockViewSet(OrganizationFilterMixin, viewsets.ModelViewSet):
    """週間稼働アンロックの申請・承認 API (kippo#33 / T18).

    - **Create (POST)**: 認証ユーザが自分の締め後の週のアンロックを `organization` + `week_start` + `reason` で申請する
      (承認待ち。`user` は申請者本人に固定)。
    - **approve (POST, detail)**: 組織admin (superuser または当該組織の `is_project_manager`) が承認し、
      再ロック期限 `expires_datetime` を設定する。承認されるとその期限まで当該週が編集可能になり、期限経過で自動再ロック。
    - 自分のアンロック申請は自分で承認できない (staff が自分の週を勝手に開けられない原則を踏襲。superuser は除く)。

    アンロックは申請ログでもあるため更新・削除は不可 (GET/POST のみ)。組織スコープ: 非superuserは所属組織の申請のみ閲覧可。
    """

    serializer_class = ProjectWeeklyEffortUnlockSerializer
    permission_classes = [IsAuthenticated]
    queryset = ProjectWeeklyEffortUnlock.objects.all().select_related("organization", "user", "approved_by").order_by("-week_start")
    http_method_names = ["get", "post", "head", "options"]

    def get_queryset(self):
        queryset = super().get_queryset()
        queryset = self.filter_by_organization(queryset, "organization")
        organization_id = self.request.query_params.get("organization", None)
        if organization_id:
            queryset = queryset.filter(organization_id=organization_id)
        return queryset

    def perform_create(self, serializer: ProjectWeeklyEffortUnlockSerializer) -> None:
        """申請者を現在のユーザに固定する (承認待ち状態で作成)。"""
        serializer.save(user=self.request.user, created_by=self.request.user, updated_by=self.request.user)

    @staticmethod
    def _is_org_admin(user: KippoUser, organization: Any) -> bool:  # noqa: ANN401
        if user.is_superuser:
            return True
        return user.organizationmembership_set.filter(organization=organization, is_project_manager=True).exists()

    @extend_schema(
        request=inline_serializer(
            name="ProjectWeeklyEffortUnlockApproveRequest",
            fields={"expires_datetime": serializers.DateTimeField(required=False, help_text="再ロック期限 (省略時はデフォルト7日後)")},
        ),
        responses={200: ProjectWeeklyEffortUnlockSerializer},
        description="アンロック申請を承認し、再ロック期限を設定する (組織admin限定)。",
    )
    @action(detail=True, methods=["post"])
    def approve(self, request: Request, pk: int | None = None) -> Response:
        """組織adminによる承認。"""
        unlock = self.get_object()
        if not self._is_org_admin(request.user, unlock.organization):
            return Response({"detail": "組織adminのみアンロックを承認できます。"}, status=HTTPStatus.FORBIDDEN)
        if unlock.created_by_id == request.user.pk and not request.user.is_superuser:
            return Response({"detail": "自分のアンロック申請は承認できません。"}, status=HTTPStatus.FORBIDDEN)
        parsed_expires = None
        raw_expires = request.data.get("expires_datetime")
        if raw_expires:
            parsed_expires = parse_datetime(raw_expires)
            if parsed_expires is None:
                return Response({"expires_datetime": "ISO8601形式の日時を指定してください。"}, status=HTTPStatus.BAD_REQUEST)
            # a tz-naive datetime would later break aware/naive comparisons in is_active(); assume JST per convention
            if timezone.is_naive(parsed_expires):
                parsed_expires = parsed_expires.replace(tzinfo=settings.JST)
            # a past relock deadline would approve an already-expired (inactive) unlock — reject it
            if parsed_expires <= timezone.now():
                return Response({"expires_datetime": "再ロック期限は未来の日時を指定してください。"}, status=HTTPStatus.BAD_REQUEST)
        unlock.approve(approved_by=request.user, expires_datetime=parsed_expires)
        return Response(self.get_serializer(unlock).data, status=HTTPStatus.OK)


class ProjectAssignmentRateViewSet(OrganizationFilterMixin, viewsets.ModelViewSet):
    """
    ViewSet for ProjectAssignmentRate model.

    Manages daily rates per role for projects.

    **Organization Scoping:**
    - Regular users can only access assignment rates for projects in organizations they belong to
    - Superusers can access assignment rates from all organizations

    **Filtering:**
    - project: Filter by project UUID

    **Permissions:**
    - All CRUD operations require authentication
    - Users can only manage rates for projects in their organizations
    """

    serializer_class = ProjectAssignmentRateSerializer
    permission_classes = [IsAuthenticated]
    queryset = ProjectAssignmentRate.objects.all().select_related("project").order_by("project", "role")

    @extend_schema(
        parameters=[
            OpenApiParameter(
                name="project",
                description="Filter by project UUID",
                required=False,
                type=str,
            ),
        ]
    )
    def list(self, request: Request, *args: Any, **kwargs: Any) -> Response:  # noqa: ANN401
        return super().list(request, *args, **kwargs)

    def get_queryset(self):
        """Filter queryset based on query parameters and user's organization membership.

        Superusers can access all assignment rates. Regular users can only access
        rates for projects in organizations they belong to.
        """
        queryset = super().get_queryset()

        # Filter by user's organization memberships through project (skip for superusers)
        queryset = self.filter_by_organization(queryset, "project__organization")

        # Filter by project parameter
        project_id = self.request.query_params.get("project", None)
        if project_id:
            queryset = queryset.filter(project__id=project_id)

        return queryset


def _user_accessible_projects(user: KippoUser) -> QuerySet:
    """Projects visible to ``user`` — all for a superuser, else those in the user's organizations."""
    return scope_to_user_organizations(KippoProject.objects.all(), user)


class KippoProjectContractViewSet(viewsets.ModelViewSet):
    """Contract (kippo#31) for a project, nested under ``/projects/{project_pk}/contract/``.

    OneToOne — a project has at most one contract. ``GET`` / ``POST`` use the collection URL
    (the list returns the single contract; POST creates it, rejecting a second). ``PUT`` / ``PATCH``
    / ``DELETE`` address the contract by its id at ``/projects/{project_pk}/contract/{id}/`` (the id
    comes from the GET response). Org-scoped: a user sees only contracts for projects in their
    organizations; superusers see all. ``project`` is taken from the URL, not the payload.
    """

    serializer_class = KippoProjectContractSerializer
    permission_classes = [IsAuthenticated]
    queryset = KippoProjectContract.objects.all().select_related("project__organization").order_by("project")

    def get_queryset(self):
        queryset = super().get_queryset().filter(project__in=_user_accessible_projects(self.request.user))
        project_pk = self.kwargs.get("project_pk")
        if project_pk:
            queryset = queryset.filter(project_id=project_pk)
        return queryset

    @staticmethod
    def _reject_if_project_closed(project: KippoProject) -> None:
        # A closed project's dates are final; the contract save mirrors its period onto the project
        # (KippoProjectContract._sync_project_period), so a contract write on a closed project would
        # silently shift locked dates. The admin blocks this via LockWhenProjectClosedInlineMixin;
        # mirror that here so the API cannot bypass the closed-project immutability.
        if project.is_closed:
            raise ValidationError("This project is closed; its contract cannot be modified.")

    def perform_create(self, serializer: KippoProjectContractSerializer) -> None:
        project = get_object_or_404(_user_accessible_projects(self.request.user), pk=self.kwargs.get("project_pk"))
        self._reject_if_project_closed(project)
        if KippoProjectContract.objects.filter(project=project).exists():
            raise ValidationError("This project already has a contract; edit it via PUT/PATCH.")
        serializer.save(project=project, created_by=self.request.user, updated_by=self.request.user)

    def perform_update(self, serializer: KippoProjectContractSerializer) -> None:
        self._reject_if_project_closed(serializer.instance.project)
        serializer.save(updated_by=self.request.user)

    def perform_destroy(self, instance: KippoProjectContract) -> None:
        self._reject_if_project_closed(instance.project)
        instance.delete()


class KippoProjectStatusCommentViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, mixins.CreateModelMixin, viewsets.GenericViewSet):
    """Status comments (``KippoProjectStatus``, kippo#64) for a project, nested under
    ``/projects/{project_pk}/status-comments/``.

    Append-only like the admin inline: list (newest first), retrieve, create — no update/delete.
    Org-scoped via the project; ``project`` comes from the URL and ``created_by`` from the acting
    user. A closed project rejects new comments (mirrors ``LockWhenProjectClosedInlineMixin``).
    The newest comment is what ``/projects/{id}/`` exposes as ``latest_comment``.
    """

    serializer_class = KippoProjectStatusCommentSerializer
    permission_classes = [IsAuthenticated]
    queryset = KippoProjectStatus.objects.all().select_related("created_by", "project__organization").order_by("-created_datetime")

    def get_queryset(self):
        queryset = super().get_queryset().filter(project__in=_user_accessible_projects(self.request.user))
        project_pk = self.kwargs.get("project_pk")
        if project_pk:
            queryset = queryset.filter(project_id=project_pk)
        return queryset

    def perform_create(self, serializer: KippoProjectStatusCommentSerializer) -> None:
        project = get_object_or_404(_user_accessible_projects(self.request.user), pk=self.kwargs.get("project_pk"))
        if project.is_closed:
            raise ValidationError("This project is closed; status comments cannot be added.")
        serializer.save(project=project, created_by=self.request.user, updated_by=self.request.user)


class KippoProjectBillingEntryViewSet(viewsets.ModelViewSet):
    """A project contract's billing-ledger entries (kippo#31), nested under
    ``/projects/{project_pk}/billing-entries/``.

    Org-scoped via the contract's project. Read + write. ``contract`` is resolved from the URL's
    project (the project must already have a contract). ``received_by`` is stamped from the acting
    user when ``is_received`` is set (mirrors the admin); ``received_datetime`` is auto-managed by
    the model.
    """

    serializer_class = KippoProjectBillingEntrySerializer
    permission_classes = [IsAuthenticated]
    queryset = KippoProjectBillingEntry.objects.all().select_related("contract__project__organization", "received_by").order_by("billing_date")

    def get_queryset(self):
        queryset = super().get_queryset().filter(contract__project__in=_user_accessible_projects(self.request.user))
        project_pk = self.kwargs.get("project_pk")
        if project_pk:
            queryset = queryset.filter(contract__project_id=project_pk)
        return queryset

    def _contract_for_request(self) -> KippoProjectContract:
        project = get_object_or_404(_user_accessible_projects(self.request.user), pk=self.kwargs.get("project_pk"))
        contract = getattr(project, "contract", None)
        if contract is None:
            raise ValidationError("This project has no contract; create the contract before adding billing entries.")
        return contract

    def perform_create(self, serializer: KippoProjectBillingEntrySerializer) -> None:
        contract = self._contract_for_request()
        # contract is read_only (set from the URL), so DRF can't build the (contract, billing_date)
        # UniqueConstraint validator — check it here so a duplicate is a clean 400, not a 500.
        billing_date = serializer.validated_data.get("billing_date")
        if contract.billing_entries.filter(billing_date=billing_date).exists():
            raise ValidationError({"billing_date": "A billing entry already exists for this contract and date."})
        received_by = self.request.user if serializer.validated_data.get("is_received") else None
        serializer.save(contract=contract, received_by=received_by, created_by=self.request.user, updated_by=self.request.user)

    def perform_update(self, serializer: KippoProjectBillingEntrySerializer) -> None:
        # Mirror the admin: stamp the acting user as receiver when newly marked received (the model
        # save() clears received_by when is_received is unset).
        is_received = serializer.validated_data.get("is_received", serializer.instance.is_received)
        received_by = self.request.user if is_received and not serializer.instance.received_by else serializer.instance.received_by
        serializer.save(received_by=received_by, updated_by=self.request.user)


@extend_schema(
    parameters=[
        OpenApiParameter("month", str, description="Filter to a single billing month, format YYYY-MM (e.g. 2026-07)."),
        OpenApiParameter("from", str, description="Filter to billing_date on/after this date, format YYYY-MM-DD."),
        OpenApiParameter("to", str, description="Filter to billing_date on/before this date, format YYYY-MM-DD."),
        OpenApiParameter("project", str, description="Filter to a single project (UUID)."),
    ]
)
class BillingEntryListViewSet(OrganizationFilterMixin, viewsets.ReadOnlyModelViewSet):
    """Flat, cross-project billing ledger for the 請求一覧 (billing list) UI — read-only.

    One row per ``KippoProjectBillingEntry`` across the request user's accessible projects
    (superusers see all), denormalized with its project / contract / customer display fields via
    ``BillingListEntrySerializer``. Org-scoped through the contract's project organization. Supports
    ``month`` / ``from`` / ``to`` / ``project`` server-side filtering to bound the window; the UI does
    its own free-text search, 完了 toggle and summation client-side over the returned rows.
    """

    serializer_class = BillingListEntrySerializer
    permission_classes = [IsAuthenticated]
    organization_lookup = "contract__project__organization"
    queryset = (
        KippoProjectBillingEntry.objects.all()
        .select_related(
            "contract__project__organization",
            "contract__project__customer",
            "contract__billed_to",
            "received_by",
        )
        .order_by("-billing_date", "contract__project__name")
    )

    @staticmethod
    def _parse_date(value: str, field: str) -> datetime.date:
        try:
            return datetime.date.fromisoformat(value)
        except ValueError as e:
            raise ValidationError({field: "Expected date format YYYY-MM-DD."}) from e

    def get_queryset(self):
        queryset = self.filter_by_organization(super().get_queryset())
        params = self.request.query_params
        month = params.get("month")
        if month:
            try:
                month_start = datetime.datetime.strptime(month, "%Y-%m").date()  # noqa: DTZ007
            except ValueError as e:
                raise ValidationError({"month": "Expected format YYYY-MM."}) from e
            queryset = queryset.filter(billing_date__year=month_start.year, billing_date__month=month_start.month)
        date_from = params.get("from")
        if date_from:
            queryset = queryset.filter(billing_date__gte=self._parse_date(date_from, "from"))
        date_to = params.get("to")
        if date_to:
            queryset = queryset.filter(billing_date__lte=self._parse_date(date_to, "to"))
        project_id = params.get("project")
        if project_id:
            if not is_uuid(project_id):
                raise ValidationError({"project": "Expected a project UUID."})
            queryset = queryset.filter(contract__project_id=project_id)
        return queryset


class ProjectMonthlyAssignmentViewSet(OrganizationFilterMixin, viewsets.ModelViewSet):
    """
    ViewSet for ProjectMonthlyAssignment model.

    Manages monthly workload percentage assignments for users on projects.

    **Organization Scoping:**
    - Regular users can only access assignments for projects in organizations they belong to
    - Superusers can access assignments from all organizations

    **Filtering:**
    - project: Filter by project UUID
    - user: Filter by user ID
    - user_username: Filter by username (exact match)
    - month: Filter by exact month (YYYY-MM-DD format, day should be 01). Defaults to the
      current month (JST) when none of month/month_gte/month_lte is supplied.
    - month_gte: Filter by month >= date (YYYY-MM-DD format)
    - month_lte: Filter by month <= date (YYYY-MM-DD format)

    **Validation:**
    - User must be a member of the project's organization
    - Month defaults to the project's start_date month if not provided
    - A warning is logged if total assignment percentage for a user exceeds 100% in an organization

    **Permissions:**
    - All CRUD operations require authentication
    - Users can only manage assignments for projects in their organizations
    """

    serializer_class = ProjectMonthlyAssignmentSerializer
    permission_classes = [IsAuthenticated]
    queryset = (
        ProjectMonthlyAssignment.objects.all()
        # project__customer backs the serializer's project_customer_name (kippo#90).
        .select_related("project__customer", "user")
        # memberships back the serializer's slack_username / slack_image_url fields — prefetched to
        # avoid a per-row OrganizationMembership query (resolved from cache in the serializer).
        .prefetch_related("user__organizationmembership_set")
        .order_by("project", "user", "-month")
    )

    @extend_schema(
        parameters=[
            OpenApiParameter(
                name="project",
                description="Filter by project UUID",
                required=False,
                type=str,
            ),
            OpenApiParameter(
                name="user",
                description="Filter by user ID",
                required=False,
                type=int,
            ),
            OpenApiParameter(
                name="user_username",
                description="Filter by username (exact match), e.g. the signed-in user's rows only.",
                required=False,
                type=str,
            ),
            OpenApiParameter(
                name="month",
                description=(
                    "Filter by exact month (YYYY-MM-DD format). When omitted (and no month_gte/month_lte), defaults to the current month in JST."
                ),
                required=False,
                type=str,
            ),
            OpenApiParameter(
                name="month_gte",
                description="Filter by month >= date (YYYY-MM-DD format)",
                required=False,
                type=str,
            ),
            OpenApiParameter(
                name="month_lte",
                description="Filter by month <= date (YYYY-MM-DD format)",
                required=False,
                type=str,
            ),
        ]
    )
    def list(self, request: Request, *args: Any, **kwargs: Any) -> Response:  # noqa: ANN401
        return super().list(request, *args, **kwargs)

    def get_queryset(self):
        """Filter queryset based on query parameters and user's organization membership.

        Superusers can access all monthly assignments. Regular users can only access
        assignments for projects in organizations they belong to.
        """
        queryset = super().get_queryset()

        # Filter by user's organization memberships through project (skip for superusers)
        queryset = self.filter_by_organization(queryset, "project__organization")

        # Filter by project parameter
        project_id = self.request.query_params.get("project", None)
        if project_id:
            queryset = queryset.filter(project__id=project_id)

        # Filter by user parameter
        user_id = self.request.query_params.get("user", None)
        if user_id:
            queryset = queryset.filter(user__id=user_id)

        # Filter by username: auth/me exposes no user id, so the UI asks for its own rows by username.
        user_username = self.request.query_params.get("user_username", None)
        if user_username:
            queryset = queryset.filter(user__username=user_username)

        month = self.request.query_params.get("month", None)
        month_gte = self.request.query_params.get("month_gte", None)
        month_lte = self.request.query_params.get("month_lte", None)

        # On the list view with no month filter at all → default to the current month (JST).
        # Detail actions (retrieve/update/destroy) must reach a row in any month by pk, so the
        # default is list-only. Explicit range filters (month_gte/month_lte) are left as-is.
        # `timezone.localdate()` resolves in settings.TIME_ZONE ("Asia/Tokyo").
        if self.action == "list" and not any((month, month_gte, month_lte)):
            month = timezone.localdate().replace(day=1)

        # Filter by month parameter (exact match)
        if month:
            queryset = queryset.filter(month=month)
        # Filter by month_gte parameter
        if month_gte:
            queryset = queryset.filter(month__gte=month_gte)
        # Filter by month_lte parameter
        if month_lte:
            queryset = queryset.filter(month__lte=month_lte)

        return queryset

    @extend_schema(
        request=None,
        responses={
            200: inline_serializer(
                name="AutoExtendResponse",
                fields={
                    "created": ProjectMonthlyAssignmentSerializer(many=True),
                    "skip_reason": serializers.CharField(allow_null=True),
                },
            ),
        },
    )
    def auto_extend(self, request: Request, project_id: str) -> Response:
        """Manually trigger auto-create of future-month assignments for `project_id` (kippo#19).

        Body: empty.
        Response 200: ``{"created": [...rows...], "skip_reason": null | "<enum>"}``.

        Permission: organization-scoped — non-members get 403 (matches list/retrieve scoping).
        """
        try:
            project = KippoProject.objects.select_related("organization").get(pk=project_id)
        except KippoProject.DoesNotExist:
            return Response({"detail": "Project not found"}, status=HTTPStatus.NOT_FOUND)

        user = request.user
        if not user_can_access_organization(user, project.organization_id):
            return Response({"detail": "Forbidden"}, status=HTTPStatus.FORBIDDEN)

        triggered_by = user if user.is_authenticated else None
        created_rows, skip_reason = auto_create_future_assignments(project, triggered_by)
        serializer = ProjectMonthlyAssignmentSerializer(created_rows, many=True)
        return Response(
            {
                "created": serializer.data,
                "skip_reason": skip_reason.value if isinstance(skip_reason, SkipReason) else None,
            },
            status=HTTPStatus.OK,
        )

    @extend_schema(
        request=ProjectParticipantCreateSerializer,
        responses={
            201: OpenApiResponse(ProjectParticipantResponseSerializer, description="At least one month was created."),
            200: OpenApiResponse(ProjectParticipantResponseSerializer, description="Every month already existed; nothing was created."),
            400: OpenApiResponse(
                description=(
                    "Invalid body, user not in the project's organization, user inactive (non-admin caller), "
                    "or project start_date/target_date missing."
                )
            ),
            403: OpenApiResponse(description="Caller is not a member of the project's organization."),
            404: OpenApiResponse(description="Project not found."),
        },
    )
    def add_participant(self, request: Request, project_id: str) -> Response:
        """Add a project participant (kippo#72, kippo#75).

        Creates the ProjectParticipant (when the user is not one yet) and one ProjectMonthlyAssignment per
        remaining month: from the later of the current month (JST) and the `start_date` month, through the
        `target_date` month (R1). Months where (project, user, month) already exists are skipped, never
        overwritten; an existing participant's stored defaults are left unchanged. Auto-extend does not run.

        Permission: organization-scoped like `auto_extend` — non-members get 403.
        """
        project, error_response = self._participant_project(request, project_id)
        if error_response:
            return error_response

        request_serializer = ProjectParticipantCreateSerializer(data=request.data)
        request_serializer.is_valid(raise_exception=True)
        participant_user = request_serializer.validated_data["user"]
        if not participant_user.is_active and not request.user.is_organization_admin_of(project.organization):
            # inactive users are selectable only by the organization's admins (kiconiaworks/kippo#103)
            raise ValidationError({"user": [_("This user is inactive.")]}, code="inactive_user")
        percentage = request_serializer.validated_data["percentage"]
        role = request_serializer.validated_data["role"]

        missing_dates = {
            field: f"Project '{project.name}' has no {field}; set it before adding participants."
            for field in ("start_date", "target_date")
            if getattr(project, field) is None
        }
        if missing_dates:
            raise ValidationError(missing_dates)
        # Also applies when the user is already a participant: the request is still an add.
        period_error = participant_period_error(project)
        if period_error:
            field, message, code = period_error
            raise ValidationError({field: [message]}, code=code)

        try:
            with transaction.atomic():
                participant = ProjectParticipant.objects.filter(project=project, user=participant_user).first()
                if participant is None:
                    # save() runs full_clean() → ProjectParticipant.clean() validates org membership.
                    participant = ProjectParticipant(
                        project=project,
                        user=participant_user,
                        percentage=percentage,
                        role=role,
                        created_by=request.user,
                        updated_by=request.user,
                    )
                    participant.save()
                created_rows, skipped_months = create_remaining_assignments(participant, request.user, percentage=percentage, role=role)
        except DjangoValidationError as exc:
            raise ValidationError(serializers.as_serializer_error(exc)) from exc

        response_serializer = ProjectParticipantResponseSerializer({"created": created_rows, "skipped_months": skipped_months})
        return Response(response_serializer.data, status=HTTPStatus.CREATED if created_rows else HTTPStatus.OK)

    @extend_schema(
        responses={
            200: ProjectParticipantSerializer(many=True),
            403: OpenApiResponse(description="Caller is not a member of the project's organization."),
            404: OpenApiResponse(description="Project not found."),
        },
    )
    def list_participants(self, request: Request, project_id: str) -> Response:
        """List the project's participants (kippo#75), ordered by username."""
        project, error_response = self._participant_project(request, project_id)
        if error_response:
            return error_response
        participants = project.participants.select_related("user").order_by("user__username")
        return Response(ProjectParticipantSerializer(participants, many=True).data)

    @staticmethod
    def _participant_project(request: Request, project_id: str) -> tuple[KippoProject | None, Response | None]:
        """Resolve the project for the participants endpoints: 404 when missing, 403 for non-members."""
        try:
            project = KippoProject.objects.select_related("organization").get(pk=project_id)
        except KippoProject.DoesNotExist:
            return None, Response({"detail": "Project not found"}, status=HTTPStatus.NOT_FOUND)
        if not user_can_access_organization(request.user, project.organization_id):
            return None, Response({"detail": "Forbidden"}, status=HTTPStatus.FORBIDDEN)
        return project, None


MONTHLY_COST_FILTER_PARAMETERS = [
    OpenApiParameter(name="project", description="Filter by project UUID", required=False, type=str),
    OpenApiParameter(name="service", description="Filter by service type", required=False, type=str),
    OpenApiParameter(name="month", description="Filter by exact month (YYYY-MM-DD format)", required=False, type=str),
    OpenApiParameter(name="month_gte", description="Filter by month >= date (YYYY-MM-DD format)", required=False, type=str),
    OpenApiParameter(name="month_lte", description="Filter by month <= date (YYYY-MM-DD format)", required=False, type=str),
]


class ProjectMonthlyCostViewSet(OrganizationFilterMixin, viewsets.ModelViewSet):
    """
    ViewSet for ProjectMonthlyCost model.

    Manages monthly cost entries for projects.

    **Organization Scoping:**
    - Regular users can only access costs for projects in organizations they belong to
    - Superusers can access costs from all organizations

    **Filtering:**
    - project: Filter by project UUID
    - service: Filter by service type
    - month: Filter by exact month (YYYY-MM-DD format, day should be 01)
    - month_gte: Filter by month >= date (YYYY-MM-DD format)
    - month_lte: Filter by month <= date (YYYY-MM-DD format)

    **Permissions:**
    - All CRUD operations require authentication
    - Users can only manage costs for projects in their organizations
    """

    serializer_class = ProjectMonthlyCostSerializer
    permission_classes = [IsAuthenticated]
    # created_datetime orders the services of one project month, so a row keeps its place across pages
    queryset = ProjectMonthlyCost.objects.all().select_related("project").order_by("project", "-month", "created_datetime")

    @extend_schema(parameters=MONTHLY_COST_FILTER_PARAMETERS)
    def list(self, request: Request, *args: Any, **kwargs: Any) -> Response:  # noqa: ANN401
        return super().list(request, *args, **kwargs)

    @extend_schema(
        parameters=MONTHLY_COST_FILTER_PARAMETERS,
        responses=ProjectMonthlyCostSummarySerializer(many=True),
        description=(
            "Cost per project month and currency, summed over services. Not paginated. "
            "Rows without a month are left out. Same filters and organization scoping as the list."
        ),
    )
    @action(detail=False, methods=["get"], url_path="summary", pagination_class=None)
    def summary(self, request: Request) -> Response:  # noqa: ARG002
        """The project-status cost sparkline needs only these sums, not every row with its itemized_cost (kippo#91)."""
        rows = (
            self.get_queryset()
            .select_related(None)
            .filter(month__isnull=False)
            .values("project", "month", "currency")
            .annotate(total=Sum("cost"))
            # replaces the list ordering, whose created_datetime would otherwise join the GROUP BY
            .order_by("project", "month", "currency")
        )
        return Response(ProjectMonthlyCostSummarySerializer(rows, many=True).data)

    def get_queryset(self):
        """Filter queryset based on query parameters and user's organization membership.

        Superusers can access all monthly costs. Regular users can only access
        costs for projects in organizations they belong to.
        """
        queryset = super().get_queryset()

        # Filter by user's organization memberships through project (skip for superusers)
        queryset = self.filter_by_organization(queryset, "project__organization")

        # Filter by project parameter
        project_id = self.request.query_params.get("project", None)
        if project_id:
            queryset = queryset.filter(project__id=project_id)

        # Filter by service parameter
        service = self.request.query_params.get("service", None)
        if service:
            queryset = queryset.filter(service=service)

        # Filter by month parameter (exact match)
        month = self.request.query_params.get("month", None)
        if month:
            queryset = queryset.filter(month=month)

        # Filter by month_gte parameter
        month_gte = self.request.query_params.get("month_gte", None)
        if month_gte:
            queryset = queryset.filter(month__gte=month_gte)

        # Filter by month_lte parameter
        month_lte = self.request.query_params.get("month_lte", None)
        if month_lte:
            queryset = queryset.filter(month__lte=month_lte)

        return queryset


class KippoProjectUserStatisfactionResultViewSet(OrganizationFilterMixin, viewsets.ModelViewSet):
    """
    ViewSet for KippoProjectUserStatisfactionResult model (振り返り従業員アンケート).

    Manages project closure retrospective survey results.

    **Organization Scoping:**
    - Regular users can only access surveys for projects in organizations they belong to
    - Superusers can access surveys from all organizations

    **Filtering:**
    - project: Filter by project UUID
    - user: Filter by user ID (created_by)

    **Permissions:**
    - Read (GET): Authenticated users (organization-scoped for regular users)
    - Create (POST): Authenticated users (user is auto-set to current user)
    - Update (PUT/PATCH): Authenticated users (own entries only, by created_by; superusers: all)
    - Delete (DELETE): Superusers only
    """

    serializer_class = KippoProjectUserStatisfactionResultSerializer
    permission_classes = [IsSuperuserOrReadUpdateCreateOwnCreatedBy]
    queryset = KippoProjectUserStatisfactionResult.objects.all().select_related("project", "created_by").order_by("-created_datetime")

    def perform_create(self, serializer: KippoProjectUserStatisfactionResultSerializer) -> None:
        """Auto-set the created_by to the current authenticated user on create."""
        serializer.save(created_by=self.request.user)

    @extend_schema(
        parameters=[
            OpenApiParameter(
                name="project",
                description="Filter by project UUID",
                required=False,
                type=str,
            ),
            OpenApiParameter(
                name="user",
                description="Filter by user ID (created_by)",
                required=False,
                type=int,
            ),
        ]
    )
    def list(self, request: Request, *args: Any, **kwargs: Any) -> Response:  # noqa: ANN401
        return super().list(request, *args, **kwargs)

    def get_queryset(self):
        """Filter queryset based on query parameters and user's organization membership.

        Superusers can access all surveys. Regular users can only access
        surveys for projects in organizations they belong to.
        """
        queryset = super().get_queryset()

        # Filter by user's organization memberships through project (skip for superusers)
        queryset = self.filter_by_organization(queryset, "project__organization")

        # Filter by project parameter
        project_id = self.request.query_params.get("project", None)
        if project_id:
            queryset = queryset.filter(project__id=project_id)

        # Filter by user parameter (created_by)
        user_id = self.request.query_params.get("user", None)
        if user_id:
            queryset = queryset.filter(created_by__id=user_id)

        return queryset
