import json
from typing import TYPE_CHECKING

from django.conf import settings
from django.contrib import admin
from django.contrib.admin.apps import AdminConfig
from django.contrib.admin.views.autocomplete import AutocompleteJsonView
from django.db.models import ForeignKey, Model, QuerySet
from django.forms import BaseFormSet, Form, widgets
from django.http import (
    HttpResponse,
    request as DjangoRequest,  # noqa: N812
)

from commons.functions import ui_url
from commons.viewsets import scope_to_user_organizations

if TYPE_CHECKING:
    from accounts.models import KippoUser


class KippoAdminConfig(AdminConfig):
    default_site = "commons.admin.KippoAdminSite"


class UserCreatedBaseModelAdmin(admin.ModelAdmin):
    def save_model(self, request: DjangoRequest, obj: Model, form: Form, change: bool):
        if getattr(obj, "pk", None) is None:
            obj.created_by = request.user
            obj.updated_by = request.user
        else:
            obj.updated_by = request.user
        obj.save()

    def save_formset(self, request: DjangoRequest, form: Form, formset: BaseFormSet, change: bool):
        instances = formset.save(commit=False)
        for obj in formset.deleted_objects:
            obj.delete()
        for instance in instances:
            if instance.id is None:
                instance.created_by = request.user  # only update created_by once!

            instance.updated_by = request.user
            instance.save()
        formset.save_m2m()


class ProjectOrganizationScopedAdminMixin:
    """Limit the admin's rows to those whose `project` belongs to one of the requesting user's organizations (superusers see all).

    NOTE: Must be placed BEFORE admin.ModelAdmin
    """

    def get_queryset(self, request: DjangoRequest):
        qs = super().get_queryset(request)
        if request.user.is_superuser:
            return qs
        return qs.filter(project__organization__in=request.user.organizations)


class AllowIsStaffAdminMixin:
    """NOTE: Must be placed BEFORE admin.ModelAdmin"""

    def check_perm(self, user_obj: "KippoUser"):
        if not user_obj.is_active or user_obj.is_anonymous:
            return False
        return user_obj.is_superuser or user_obj.is_staff

    def has_view_permission(self, request: DjangoRequest, obj: Model | None = None):
        return self.check_perm(request.user)

    def has_add_permission(self, request: DjangoRequest, obj: Model | None = None):  # inline has_add_permission passes object
        return self.check_perm(request.user)

    def has_change_permission(self, request: DjangoRequest, obj: Model | None = None):
        return self.check_perm(request.user)

    def has_delete_permission(self, request: DjangoRequest, obj: Model | None = None):
        return self.check_perm(request.user)

    def has_module_permission(self, request: DjangoRequest):
        return self.check_perm(request.user)


class AllowIsStaffReadonlyMixin:
    def check_perm(self, user_obj: "KippoUser"):
        if not user_obj.is_active or user_obj.is_anonymous:
            return False
        return user_obj.is_superuser or user_obj.is_staff

    def has_add_permission(self, request: DjangoRequest, obj: Model | None = None):  # inline has_add_permission passes object
        if not request.user.is_active or request.user.is_anonymous:
            return False
        return request.user.is_superuser

    def has_change_permission(self, request: DjangoRequest, obj: Model | None = None):
        if not request.user.is_active or request.user.is_anonymous:
            return False
        return request.user.is_superuser

    def has_delete_permission(self, request: DjangoRequest, obj: Model | None = None):
        if not request.user.is_active or request.user.is_anonymous:
            return False
        return request.user.is_superuser

    def has_module_permission(self, request: DjangoRequest, obj: Model | None = None):
        return self.check_perm(request.user)


class AllowIsSuperuserAdminMixin:
    def check_perm(self, user_obj: "KippoUser"):
        if not user_obj.is_active or user_obj.is_anonymous:
            return False
        return user_obj.is_superuser

    def has_add_permission(self, request: DjangoRequest, obj: Model | None = None):  # inline has_add_permission passes object
        return self.check_perm(request.user)

    def has_change_permission(self, request: DjangoRequest, obj: Model | None = None):
        return self.check_perm(request.user)

    def has_delete_permission(self, request: DjangoRequest, obj: Model | None = None):
        return self.check_perm(request.user)

    def has_module_permission(self, request: DjangoRequest):
        return self.check_perm(request.user)


class SuperuserViewOnlyAdminMixin:
    """Read-only admin visible to superusers. NOTE: Must be placed BEFORE admin.ModelAdmin"""

    def has_view_permission(self, request: DjangoRequest, obj: Model | None = None) -> bool:
        # only for superusers, cannot return False, the module
        # wouldn't be visible in admin
        return request.user.is_superuser and request.method != "POST"


class OrganizationAdminScopedAdminMixin:
    """Add / change rights and rows limited to the organizations the user administers.

    For a ModelAdmin whose model has an `organization` FK. Gates read `KippoUser.admin_organizations`,
    never plain membership. NOTE: Must be placed BEFORE the AllowIs* mixins and admin.ModelAdmin.
    """

    @staticmethod
    def _is_any_organization_admin(user: "KippoUser") -> bool:
        if not user.is_active or user.is_anonymous:
            return False
        return user.is_superuser or user.admin_organizations.exists()

    def _may_write(self, request: DjangoRequest, obj: Model | None = None) -> bool:
        user = request.user
        if not user.is_active or user.is_anonymous:
            return False
        if user.is_superuser:
            return True
        if obj is None:
            # changelist/add-button rendering: any administered organization is enough
            return self._is_any_organization_admin(user)
        return user.is_organization_admin_of(obj.organization)

    def has_add_permission(self, request: DjangoRequest, obj: Model | None = None) -> bool:
        return self._may_write(request, obj)

    def has_change_permission(self, request: DjangoRequest, obj: Model | None = None) -> bool:
        return self._may_write(request, obj)

    def get_queryset(self, request: DjangoRequest) -> QuerySet:
        qs = super().get_queryset(request)
        if request.user.is_superuser:
            return qs
        # scoped to ADMINISTERED organizations, not merely joined ones -- this queryset also
        # backs get_object(), so it bounds which rows the change / delete views can load.
        return qs.filter(organization__in=request.user.admin_organizations)


class OrganizationTaskQuerysetModelAdminMixin:
    def get_queryset(self, request: DjangoRequest) -> QuerySet:
        qs = super().get_queryset(request)
        if request.user.is_superuser:
            return qs
        return qs.filter(project__organization__in=request.user.organizations).order_by("project__organization").distinct()


class OrganizationScopedForeignKeyAdminMixin:
    """Limit FK form choices to rows of the requesting user's organizations (superusers see all).

    `organization_scoped_foreignkeys` maps a FK field name to the ORM path from the related model to its
    organization (as in `scope_to_user_organizations`). The form's ModelChoiceField validates the submitted
    pk against this queryset, so a forged POST with another organization's row is rejected.
    NOTE: Must be placed BEFORE admin.ModelAdmin
    """

    organization_scoped_foreignkeys: dict[str, str] = {}

    def formfield_for_foreignkey(self, db_field: ForeignKey, request: DjangoRequest, **kwargs):
        organization_lookup = self.organization_scoped_foreignkeys.get(db_field.name)
        if not organization_lookup or request.user.is_superuser:
            return super().formfield_for_foreignkey(db_field, request, **kwargs)
        queryset = kwargs.get("queryset")
        if queryset is None:
            queryset = self.get_field_queryset(kwargs.get("using"), db_field, request)
        if queryset is None:
            queryset = db_field.remote_field.model._default_manager.using(kwargs.get("using"))
        kwargs["queryset"] = scope_to_user_organizations(queryset, request.user, organization_lookup).distinct()
        return super().formfield_for_foreignkey(db_field, request, **kwargs)


class OrganizationQuerysetModelAdminMixin:
    def get_queryset(self, request: DjangoRequest) -> QuerySet:
        qs = super().get_queryset(request)
        if request.user.is_superuser:
            return qs
        # get user organizations
        return (
            qs.filter(organizationmembership__organization__in=request.user.organizations).order_by("organizationmembership__organization").distinct()
        )


class KippoAutocompleteJsonView(AutocompleteJsonView):
    """Autocomplete results labelled by the ModelAdmin rather than always by ``str(obj)``.

    A ModelAdmin opts in by defining ``autocomplete_result_label(obj)``. Needed where a form labels the
    select with something other than __str__ (KippoProjectBaseAdmin: project.name, vs. the model's
    "KippoProject(顧客名 名前)") -- without it the option text would change the moment a row is picked
    from the dropdown.
    """

    def serialize_result(self, obj: Model, to_field_name: str) -> dict:
        result = super().serialize_result(obj, to_field_name)
        get_label = getattr(self.model_admin, "autocomplete_result_label", None)
        if get_label:
            result["text"] = get_label(obj)
        return result


class KippoAdminSite(admin.AdminSite):
    # update displayed header/title
    site_header = settings.SITE_HEADER
    site_title = settings.SITE_TITLE
    site_url = ui_url("weekly-effort")

    # apps pinned to the top of the admin index, in this order; remaining apps keep Django's default order
    APP_PRIORITY = ("customers", "projects")

    @property
    def login_form(self) -> type[Form]:
        from commons.forms import KippoAdminAuthenticationForm  # needs the user model, not loaded yet when this module is

        return KippoAdminAuthenticationForm

    def autocomplete_view(self, request: DjangoRequest) -> HttpResponse:
        # site-wide endpoint (there is no per-ModelAdmin autocomplete view) -- swapped for the subclass
        # that honours each admin's autocomplete_result_label.
        return KippoAutocompleteJsonView.as_view(admin_site=self)(request)

    def _app_sort_key(self, app: dict) -> int:
        app_label = app["app_label"]
        if app_label in self.APP_PRIORITY:
            return self.APP_PRIORITY.index(app_label)
        return len(self.APP_PRIORITY)

    def get_app_list(self, request: DjangoRequest, app_label: str | None = None) -> list:
        # stable sort keeps Django's default order for apps not in APP_PRIORITY
        return sorted(super().get_app_list(request, app_label), key=self._app_sort_key)


admin_site = KippoAdminSite(name="kippoadmin")


class PrettyJSONWidget(widgets.Textarea):
    def format_value(self, value: str) -> str:
        try:
            value = json.dumps(json.loads(value), indent=4, ensure_ascii=False, sort_keys=True)
        except json.JSONDecodeError:
            return super().format_value(value)
        # these lines will try to adjust size of TextArea to fit to content
        row_lengths = [len(r) for r in value.split("\n")]
        self.attrs["rows"] = min(max(len(row_lengths) + 2, 10), 30)
        self.attrs["cols"] = min(max(max(row_lengths) + 2, 50), 120)
        return value
