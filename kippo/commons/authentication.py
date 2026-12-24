"""API authentication classes that keep read-only accounts (`KippoUser.is_api_readonly`) from writing.

The check runs during authentication, before any view permission: viewsets set their own `permission_classes`,
so a default permission class would not cover them.
"""

from typing import TYPE_CHECKING, Any

from accounts.tokens import get_user_from_claims
from django.utils.translation import gettext_lazy as _
from drf_spectacular.authentication import SessionScheme
from drf_spectacular.contrib.rest_framework_simplejwt import SimpleJWTScheme
from rest_framework.authentication import SessionAuthentication
from rest_framework.exceptions import PermissionDenied
from rest_framework.permissions import SAFE_METHODS
from rest_framework.request import Request
from rest_framework_simplejwt.authentication import JWTAuthentication
from rest_framework_simplejwt.tokens import Token

if TYPE_CHECKING:
    from accounts.models import KippoUser

API_READONLY_MESSAGE = _("This account has read-only access to the API.")


class ApiReadonlyMixin:
    def authenticate(self, request: Request) -> tuple[Any, Any] | None:
        result = super().authenticate(request)
        if result and result[0].is_api_readonly and request.method not in SAFE_METHODS:
            raise PermissionDenied(API_READONLY_MESSAGE)
        return result


class KippoJWTAuthentication(ApiReadonlyMixin, JWTAuthentication):
    def get_user(self, validated_token: Token) -> "KippoUser":
        return get_user_from_claims(validated_token) or super().get_user(validated_token)


class KippoSessionAuthentication(ApiReadonlyMixin, SessionAuthentication):
    pass


# drf-spectacular matches authentication classes exactly: without these the schema loses its security definitions
class KippoJWTScheme(SimpleJWTScheme):
    target_class = "commons.authentication.KippoJWTAuthentication"


class KippoSessionScheme(SessionScheme):
    target_class = "commons.authentication.KippoSessionAuthentication"
