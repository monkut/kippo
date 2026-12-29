"""ViewSets for Accounts API."""

import datetime
import logging
from collections import defaultdict
from http import HTTPStatus
from typing import Any

from commons.viewsets import OrganizationFilterMixin, user_can_access_organization
from dateutil.relativedelta import relativedelta
from django.conf import settings
from django.shortcuts import get_object_or_404
from drf_spectacular.utils import OpenApiParameter, OpenApiResponse, extend_schema, inline_serializer
from rest_framework import viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.mixins import CreateModelMixin, DestroyModelMixin, ListModelMixin, RetrieveModelMixin
from rest_framework.permissions import BasePermission, IsAuthenticated
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.viewsets import GenericViewSet

from .invitations import send_invitation_email
from .models import (
    KippoOrganization,
    OrganizationHoliday,
    OrganizationInvite,
    OrganizationMembership,
    PersonalHoliday,
    PublicHoliday,
    organization_holiday_dates,
)
from .serializers import (
    OrganizationHolidaySerializer,
    OrganizationInviteSentSerializer,
    OrganizationInviteSerializer,
    OrganizationMemberDetailSerializer,
    OrganizationSerializer,
    PersonalHolidaySerializer,
    PublicHolidaySerializer,
)

logger = logging.getLogger(__name__)


def _calc_available_workdays_in_month(
    memberships: list[OrganizationMembership],
    month_start: datetime.date,
) -> dict[Any, int]:
    """Return {user_id: available_workdays_count} for the calendar month starting at `month_start`.

    Available = committed weekdays in the month, minus public holidays for the
    user's holiday_country (else the organization's default_holiday_country, kippo#126), minus the membership organization's holidays, minus the
    user's personal holidays. Batched to avoid
    N+1 queries.
    """
    month_end = month_start + relativedelta(months=1) - datetime.timedelta(days=1)
    user_ids = [m.user_id for m in memberships]

    # Personal holidays touching the month (expand by `duration`).
    personal_by_user: dict[Any, set[datetime.date]] = defaultdict(set)
    earliest_relevant_start = month_start - datetime.timedelta(days=365)
    for ph in PersonalHoliday.objects.filter(user_id__in=user_ids, day__gte=earliest_relevant_start, day__lte=month_end):
        for offset in range(ph.duration):
            d = ph.day + datetime.timedelta(days=offset)
            if month_start <= d <= month_end:
                personal_by_user[ph.user_id].add(d)

    # Public holidays per country for the month window.
    country_by_user = {m.user_id: m.user.holiday_country_id or m.organization.default_holiday_country_id for m in memberships}
    country_ids = {country_id for country_id in country_by_user.values() if country_id}
    public_by_country: dict[Any, set[datetime.date]] = defaultdict(set)
    if country_ids:
        for ph in PublicHoliday.objects.filter(country_id__in=country_ids, day__gte=month_start, day__lte=month_end):
            public_by_country[ph.country_id].add(ph.day)

    org_holidays = organization_holiday_dates((m.organization_id for m in memberships), month_start, month_end)

    result: dict[Any, int] = {}
    for membership in memberships:
        committed = set(membership.committed_weekdays)
        personal = personal_by_user.get(membership.user_id, set())
        public = public_by_country.get(country_by_user[membership.user_id], set()) | org_holidays[membership.organization_id]
        count = 0
        current = month_start
        while current <= month_end:
            if current.weekday() in committed and current not in personal and current not in public:
                count += 1
            current += datetime.timedelta(days=1)
        result[membership.user_id] = count
    return result


class PersonalHolidayViewSet(viewsets.ModelViewSet):
    """
    ViewSet for PersonalHoliday model (個人休日).

    Users can only manage their own personal holidays.

    **Filtering:**
    - day_gte: Filter by day greater than or equal to date (YYYY-MM-DD)
    - day_lte: Filter by day less than or equal to date (YYYY-MM-DD)

    **Permissions:**
    - All operations: Authenticated users (own holidays only)
    - User is auto-set to current user on create
    """

    serializer_class = PersonalHolidaySerializer
    permission_classes = [IsAuthenticated]
    queryset = PersonalHoliday.objects.all().select_related("user").order_by("-day")

    def perform_create(self, serializer: PersonalHolidaySerializer) -> None:
        """Auto-set the user to the current authenticated user."""
        serializer.save(user=self.request.user)

    @extend_schema(
        parameters=[
            OpenApiParameter(
                name="day_gte",
                description="Filter by day >= date (YYYY-MM-DD format)",
                required=False,
                type=str,
            ),
            OpenApiParameter(
                name="day_lte",
                description="Filter by day <= date (YYYY-MM-DD format)",
                required=False,
                type=str,
            ),
        ]
    )
    def list(self, request: Request, *args: Any, **kwargs: Any) -> Response:  # noqa: ANN401
        return super().list(request, *args, **kwargs)

    def get_queryset(self):
        """Filter queryset to only show current user's holidays."""
        queryset = super().get_queryset()

        # Users can only see their own holidays
        user = self.request.user
        queryset = queryset.filter(user=user)

        # Filter by day_gte parameter
        day_gte = self.request.query_params.get("day_gte", None)
        if day_gte:
            queryset = queryset.filter(day__gte=day_gte)

        # Filter by day_lte parameter
        day_lte = self.request.query_params.get("day_lte", None)
        if day_lte:
            queryset = queryset.filter(day__lte=day_lte)

        return queryset


_TRUTHY = ("true", "1", "yes")


class OrganizationViewSet(OrganizationFilterMixin, ListModelMixin, RetrieveModelMixin, GenericViewSet):
    """
    Read-only ViewSet for KippoOrganization.

    Exposes the organizations the requester is a member of (superusers see all),
    plus a `members` action that lists active members of a single organization.
    See kippo#14.

    **Endpoints:**
    - `GET /api/organizations/` — list orgs the user belongs to
    - `GET /api/organizations/<id>/members/` — list members of one org
    - `DELETE /api/organizations/<id>/members/<user_id>/` — remove a member, for the organization's admins (kippo#140)

    **Permissions:**
    - Read only: Authenticated users
    - Non-members of `<id>` receive 403 from the `members` action
    """

    serializer_class = OrganizationSerializer
    permission_classes = [IsAuthenticated]
    queryset = KippoOrganization.objects.all().order_by("name")

    def get_queryset(self):
        """Scope to the requester's organization memberships (superusers see all)."""
        queryset = super().get_queryset()
        # The model *is* the organization, so scope on its own primary key.
        return self.filter_by_organization(queryset, "id")

    @extend_schema(
        responses={
            HTTPStatus.OK: OpenApiResponse(
                response=inline_serializer(
                    name="OrganizationListResponse",
                    fields={"organizations": OrganizationSerializer(many=True)},
                ),
                description="Organizations the requesting user belongs to. Empty list when the user has no memberships.",
            ),
        },
        description=(
            "List the organizations the requesting user belongs to. Used by kippo-ui to "
            "render an org-wide user picker for views that are not scoped to a single project."
        ),
    )
    def list(self, request: Request, *args: Any, **kwargs: Any) -> Response:  # noqa: ANN401, ARG002
        # Wrap in a named-key response so drf-spectacular doesn't auto-paginate the schema.
        queryset = self.filter_queryset(self.get_queryset())
        serializer = self.get_serializer(queryset, many=True)
        return Response({"organizations": serializer.data})

    @extend_schema(
        parameters=[
            OpenApiParameter(name="is_developer", description="Filter to developers only.", required=False, type=bool),
            OpenApiParameter(name="is_project_manager", description="Filter to project managers only.", required=False, type=bool),
            OpenApiParameter(name="is_intern", description="true: interns only; false: non-interns only; omit for all.", required=False, type=bool),
            OpenApiParameter(name="is_staff", description="true: staff only; false: non-staff only; omit for all.", required=False, type=bool),
            OpenApiParameter(
                name="is_assignable",
                description="true: members listed in the project-assignment UIs only; false: the others; omit for all (kippo#102).",
                required=False,
                type=bool,
            ),
            OpenApiParameter(
                name="include_inactive",
                description="Include KippoUser.is_active=False users. Default false. Honored only for superusers and the organization's admins.",
                required=False,
                type=bool,
            ),
            OpenApiParameter(
                name="month",
                description=(
                    "When set (YYYY-MM-DD; any day, snapped to month start), each member's "
                    "`available_work_days` field is populated with the count of available "
                    "workdays in that month (committed weekdays minus public/personal holidays). "
                    "Omitted or invalid → `available_work_days` is null."
                ),
                required=False,
                type=str,
            ),
        ],
        responses={
            HTTPStatus.OK: OpenApiResponse(
                response=inline_serializer(
                    name="OrganizationMembersResponse",
                    fields={"members": OrganizationMemberDetailSerializer(many=True)},
                ),
                description="Members of the organization, with per-org Slack and email fields.",
            ),
            HTTPStatus.BAD_REQUEST: OpenApiResponse(description="`month` query parameter is not in YYYY-MM-DD format."),
            HTTPStatus.FORBIDDEN: OpenApiResponse(description="Requester is not a member of the organization."),
            HTTPStatus.NOT_FOUND: OpenApiResponse(description="Organization does not exist."),
        },
        description=(
            "Active members of the given organization. Excludes the unassigned bot user "
            "and (by default) KippoUser.is_active=False users. Returns the richer per-org "
            "shape (adds email and slack_* fields) that the per-project endpoint omits. "
            "Pass `?month=YYYY-MM-DD` to include each member's `available_work_days` for "
            "that calendar month — used by the assignments-matrix UI to express row totals "
            "in person-days instead of percentages."
        ),
    )
    @action(detail=True, methods=["get"], url_path="members", permission_classes=[IsAuthenticated])
    def members(self, request: Request, pk: str | None = None) -> Response:  # noqa: ARG002
        # Explicit 404 vs 403 split: 404 if the org does not exist; 403 if the requester
        # is not a member (instead of the default 404 you'd get from get_queryset filtering).
        try:
            organization = KippoOrganization.objects.get(pk=pk)
        except KippoOrganization.DoesNotExist:
            return Response({"detail": "Not found."}, status=HTTPStatus.NOT_FOUND)

        if not user_can_access_organization(request.user, organization.id):
            return Response(
                {"detail": "You are not a member of this organization."},
                status=HTTPStatus.FORBIDDEN,
            )

        # Use self.request.query_params (Any-typed) over the more strictly-typed request param
        # to match the dynamic-typing pattern already used in projects/viewsets.py for query params.
        include_inactive_raw = self.request.query_params.get("include_inactive")
        # inactive users are visible only to the organization's admins (kiconiaworks/kippo#103)
        include_inactive = (
            include_inactive_raw is not None and include_inactive_raw.lower() in _TRUTHY and request.user.is_organization_admin_of(organization)
        )

        month_raw = self.request.query_params.get("month")
        month_start: datetime.date | None = None
        if month_raw:
            try:
                month_start = datetime.datetime.strptime(month_raw, "%Y-%m-%d").date().replace(day=1)  # noqa: DTZ007
            except ValueError:
                return Response(
                    {"detail": "month must be YYYY-MM-DD"},
                    status=HTTPStatus.BAD_REQUEST,
                )

        membership_filters: dict[str, Any] = {"organization": organization}
        for key in ("is_developer", "is_project_manager", "is_intern", "is_assignable"):
            raw = self.request.query_params.get(key)
            if raw is not None:
                membership_filters[key] = raw.lower() in _TRUTHY
        is_staff_raw = self.request.query_params.get("is_staff")
        if is_staff_raw is not None:
            membership_filters["user__is_staff"] = is_staff_raw.lower() in _TRUTHY

        memberships = list(
            OrganizationMembership.objects.filter(**membership_filters)
            # holiday_country backs effective_timezone_name (KippoUser.get_timezone)
            .select_related("user__holiday_country", "organization")
            .exclude(user__username__startswith=settings.UNASSIGNED_USER_GITHUB_LOGIN_PREFIX)
            .order_by("user__username")
        )
        if not include_inactive:
            memberships = [m for m in memberships if m.user.is_active]

        workdays_by_user: dict[Any, int] = _calc_available_workdays_in_month(memberships, month_start) if month_start else {}

        payload = [
            {
                "user_id": m.user.id,
                "username": m.user.username,
                "display_name": m.user.display_name.strip() or m.user.username,
                "first_name": m.user.first_name or "",
                "last_name": m.user.last_name or "",
                "first_name_kana": m.user.first_name_kana,
                "last_name_kana": m.user.last_name_kana,
                "first_name_latin": m.user.first_name_latin,
                "last_name_latin": m.user.last_name_latin,
                "email": m.email or "",
                "github_login": m.user.github_login or "",
                "is_developer": m.is_developer,
                "is_project_manager": m.is_project_manager,
                "is_intern": m.is_intern,
                "is_assignable": m.is_assignable,
                "is_staff": m.user.is_staff,
                "slack_username": m.slack_username or "",
                "slack_user_id": m.slack_user_id or "",
                "slack_image_url": m.slack_image_url or "",
                "timezone_name": m.user.timezone_name,
                "effective_timezone_name": m.user.get_timezone(organization).key,
                "available_work_days": workdays_by_user.get(m.user_id) if month_start else None,
            }
            for m in memberships
        ]
        # Wrap in a named-key response so drf-spectacular doesn't auto-paginate the schema.
        return Response({"members": OrganizationMemberDetailSerializer(payload, many=True).data})

    @extend_schema(
        responses={
            HTTPStatus.NO_CONTENT: OpenApiResponse(description="Removed. Recorded effort, assignments and holidays stay."),
            HTTPStatus.BAD_REQUEST: OpenApiResponse(description="The member is the last admin of the organization."),
            HTTPStatus.FORBIDDEN: OpenApiResponse(description="Requester is not an admin of the organization."),
        },
        description="Remove a member from the organization. Organization admins only. The user account stays.",
    )
    @action(detail=True, methods=["delete"], url_path="members/(?P<user_id>[0-9a-f-]{36})", url_name="member")
    def remove_member(self, request: Request, pk: str | None = None, user_id: str | None = None) -> Response:
        organization = get_object_or_404(KippoOrganization, pk=pk)
        if not request.user.is_organization_admin_of(organization):
            raise PermissionDenied
        memberships = OrganizationMembership.objects.filter(organization=organization)
        membership = get_object_or_404(memberships.exclude(user__username__startswith=settings.UNASSIGNED_USER_GITHUB_LOGIN_PREFIX), user_id=user_id)
        if membership.is_admin and not memberships.filter(is_admin=True, user__is_active=True).exclude(pk=membership.pk).exists():
            raise ValidationError("組織の最後の管理者は削除できません。先に別のメンバーを管理者にしてください。")
        logger.info(f"User({request.user}) removes User({membership.user}) from ({organization.name})")
        membership.delete()
        return Response(status=HTTPStatus.NO_CONTENT)


class OrganizationInviteViewSet(CreateModelMixin, DestroyModelMixin, ListModelMixin, RetrieveModelMixin, GenericViewSet):
    """
    Invitations to the organizations the requester administers (kippo#140).

    The invited person gets an email and joins the organization at the next Google sign-in with the invited address.

    **Filtering:**
    - organization: organization id
    - is_complete: true / false

    **Permissions:**
    - Superusers and admins of the organization
    """

    serializer_class = OrganizationInviteSerializer
    permission_classes = [IsAuthenticated]
    queryset = OrganizationInvite.objects.all().select_related("organization").order_by("-created_datetime", "-pk")

    def get_queryset(self):
        queryset = super().get_queryset()
        user = self.request.user
        if not user.is_superuser:
            queryset = queryset.filter(organization__in=user.admin_organizations)
        params = self.request.query_params
        if params.get("organization"):
            queryset = queryset.filter(organization_id=params["organization"])
        if params.get("is_complete"):
            queryset = queryset.filter(is_complete=params["is_complete"].lower() in _TRUTHY)
        return queryset

    @extend_schema(
        parameters=[
            OpenApiParameter(name="organization", description="Filter by organization id", required=False, type=str),
            OpenApiParameter(name="is_complete", description="true: accepted only; false: open and expired only", required=False, type=bool),
        ]
    )
    def list(self, request: Request, *args: Any, **kwargs: Any) -> Response:  # noqa: ANN401
        return super().list(request, *args, **kwargs)

    def _send(self, invite: OrganizationInvite, status: HTTPStatus) -> Response:
        invite.email_sent = send_invitation_email(invite)
        return Response(OrganizationInviteSentSerializer(invite, context=self.get_serializer_context()).data, status=status)

    @extend_schema(responses={HTTPStatus.CREATED: OrganizationInviteSentSerializer})
    def create(self, request: Request, *args: Any, **kwargs: Any) -> Response:  # noqa: ANN401, ARG002
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        return self._send(serializer.save(created_by=request.user, updated_by=request.user), HTTPStatus.CREATED)

    @extend_schema(request=None, responses=OrganizationInviteSentSerializer)
    @action(detail=True, methods=["post"])
    def resend(self, request: Request, pk: str | None = None) -> Response:  # noqa: ARG002
        """Send the invitation again, with a new expiry date."""
        invite = self.get_object()
        if invite.is_complete:
            raise ValidationError("この招待はすでに使用されています。")
        invite.renew()
        invite.updated_by = request.user
        invite.save()
        return self._send(invite, HTTPStatus.OK)

    def perform_destroy(self, instance: OrganizationInvite) -> None:
        """Withdraw. An accepted invitation is a record of who joined: remove the member instead."""
        if instance.is_complete:
            raise ValidationError("この招待はすでに使用されています。")
        instance.delete()


class IsSuperuserToCreate(BasePermission):
    """Creating is for superusers, as in the Django admin (staff read only)."""

    def has_permission(self, request: Request, view: GenericViewSet) -> bool:
        return view.action != "create" or bool(request.user and request.user.is_superuser)


class PublicHolidayViewSet(CreateModelMixin, ListModelMixin, RetrieveModelMixin, GenericViewSet):
    """
    ViewSet for PublicHoliday model (祝日).

    Public holidays of the authenticated user's holiday_country, else of their organization's
    default_holiday_country. A superuser may read another
    country's with `country`, and create holidays.

    **Filtering:**
    - day_gte: Filter by day greater than or equal to date (YYYY-MM-DD)
    - day_lte: Filter by day less than or equal to date (YYYY-MM-DD)
    - country: ISO-3166 alpha-3 code (superusers only; others always get their holiday_country)

    **Permissions:**
    - Read: Authenticated users (their holiday_country only)
    - Create (POST): Superusers. `country` is the ISO-3166 alpha-3 code; one holiday per country and day
    """

    serializer_class = PublicHolidaySerializer
    permission_classes = [IsAuthenticated, IsSuperuserToCreate]
    queryset = PublicHoliday.objects.all().select_related("country").order_by("-day")

    @extend_schema(
        parameters=[
            OpenApiParameter(
                name="day_gte",
                description="Filter by day >= date (YYYY-MM-DD format)",
                required=False,
                type=str,
            ),
            OpenApiParameter(
                name="day_lte",
                description="Filter by day <= date (YYYY-MM-DD format)",
                required=False,
                type=str,
            ),
            OpenApiParameter(
                name="country",
                description="ISO-3166 alpha-3 code. Superusers only; other users always get their holiday_country.",
                required=False,
                type=str,
            ),
        ]
    )
    def list(self, request: Request, *args: Any, **kwargs: Any) -> Response:  # noqa: ANN401
        return super().list(request, *args, **kwargs)

    def get_queryset(self):
        """Filter queryset to the user's holiday country (KippoUser.get_holiday_country)."""
        queryset = super().get_queryset()

        # Filter by user's holiday_country (a superuser may name another country)
        user = self.request.user
        country_code = self.request.query_params.get("country")
        if user.is_superuser and country_code:
            queryset = queryset.filter(country__alpha_3=country_code.upper())
        else:
            # the user's own, else their organization's default (kippo#126); without either: none
            queryset = queryset.filter(country=user.get_holiday_country())

        # Filter by day_gte parameter
        day_gte = self.request.query_params.get("day_gte", None)
        if day_gte:
            queryset = queryset.filter(day__gte=day_gte)

        # Filter by day_lte parameter
        day_lte = self.request.query_params.get("day_lte", None)
        if day_lte:
            queryset = queryset.filter(day__lte=day_lte)

        return queryset


class OrganizationHolidayViewSet(CreateModelMixin, ListModelMixin, RetrieveModelMixin, GenericViewSet):
    """
    ViewSet for OrganizationHoliday model (会社休日, kippo#107).

    Holidays of the authenticated user's organizations (superusers: every organization). They apply
    to the organization's members and projects like public holidays.

    **Filtering:**
    - organization: organization id
    - day_gte: Filter by day greater than or equal to date (YYYY-MM-DD)
    - day_lte: Filter by day less than or equal to date (YYYY-MM-DD)

    **Permissions:**
    - Read: Authenticated users (their organizations only)
    - Create (POST): Superusers and admins of the organization; one holiday per organization and day
    """

    serializer_class = OrganizationHolidaySerializer
    permission_classes = [IsAuthenticated]
    queryset = OrganizationHoliday.objects.all().select_related("organization").order_by("-day")

    @extend_schema(
        parameters=[
            OpenApiParameter(name="organization", description="Filter by organization id", required=False, type=str),
            OpenApiParameter(name="day_gte", description="Filter by day >= date (YYYY-MM-DD format)", required=False, type=str),
            OpenApiParameter(name="day_lte", description="Filter by day <= date (YYYY-MM-DD format)", required=False, type=str),
        ]
    )
    def list(self, request: Request, *args: Any, **kwargs: Any) -> Response:  # noqa: ANN401
        return super().list(request, *args, **kwargs)

    def get_queryset(self):
        queryset = super().get_queryset()
        user = self.request.user
        if not user.is_superuser:
            queryset = queryset.filter(organization__in=user.organizations)
        params = self.request.query_params
        if params.get("organization"):
            queryset = queryset.filter(organization_id=params["organization"])
        if params.get("day_gte"):
            queryset = queryset.filter(day__gte=params["day_gte"])
        if params.get("day_lte"):
            queryset = queryset.filter(day__lte=params["day_lte"])
        return queryset

    def perform_create(self, serializer: OrganizationHolidaySerializer) -> None:
        serializer.save(created_by=self.request.user, updated_by=self.request.user)
