"""Browser login for kippo-cli: a signed-in user approves the CLI, which receives a JWT pair for their account.

OAuth "native app" flow (RFC 8252, with PKCE from RFC 7636):
1. kippo-cli listens on 127.0.0.1:<port> and opens `cli_login` with the hash (code_challenge) of a secret it keeps.
2. The user signs in (Google) and approves. The browser is sent to 127.0.0.1:<port> with a short-lived signed code.
3. kippo-cli exchanges the code and its secret (code_verifier) for tokens at `CliTokenView`. Without the secret the code is useless.
"""

import base64
import hashlib
import hmac
import re
from urllib.parse import urlencode

from django import forms
from django.core import signing
from django.core.validators import RegexValidator
from django.http import HttpRequest, HttpResponse, HttpResponseBadRequest, HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods
from drf_spectacular.utils import extend_schema
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied
from rest_framework.permissions import AllowAny
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework_simplejwt.tokens import RefreshToken

from .models import KippoUser

CODE_SALT = "accounts.cli_login"
CODE_MAX_AGE_SECONDS = 60
MIN_PORT = 1024
MAX_PORT = 65535
# base64url SHA-256, without padding
CODE_CHALLENGE_PATTERN = re.compile(r"^[A-Za-z0-9_-]{43}\Z")
STATE_PATTERN = re.compile(r"^[A-Za-z0-9_-]{16,128}\Z")


class CliLoginForm(forms.Form):
    """Query parameters that kippo-cli opens the approval page with."""

    port = forms.IntegerField(min_value=MIN_PORT, max_value=MAX_PORT)
    state = forms.CharField(validators=[RegexValidator(STATE_PATTERN)])
    code_challenge = forms.CharField(validators=[RegexValidator(CODE_CHALLENGE_PATTERN)])


def get_code_challenge(code_verifier: str) -> str:
    digest = hashlib.sha256(code_verifier.encode()).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


@never_cache
@require_http_methods(["GET", "POST"])
def cli_login(request: HttpRequest) -> HttpResponse:
    """Approval page. Signed-out users go straight to Google and come back here: the admin login page drops `next` and refuses non-staff."""
    form = CliLoginForm(request.GET)
    if not form.is_valid():
        return HttpResponseBadRequest("Invalid kippo-cli login request. Run `kippo-cli login` again.")
    if not request.user.is_authenticated:
        query = urlencode({"next": request.get_full_path()})
        return HttpResponseRedirect(f"{reverse('social:begin', args=['google-oauth2'])}?{query}")
    if request.method != "POST":
        return render(request, "accounts/cli_login.html", {"username": request.user.username})
    code = signing.dumps({"user_id": str(request.user.pk), "code_challenge": form.cleaned_data["code_challenge"]}, salt=CODE_SALT)
    # the host is fixed: a code only ever goes to the computer the browser runs on
    query = urlencode({"code": code, "state": form.cleaned_data["state"]})
    return HttpResponseRedirect(f"http://127.0.0.1:{form.cleaned_data['port']}/callback?{query}")


class CliTokenRequestSerializer(serializers.Serializer):
    code = serializers.CharField(max_length=1024)
    code_verifier = serializers.CharField(min_length=43, max_length=128)


class CliTokenSerializer(serializers.Serializer):
    username = serializers.CharField()
    access = serializers.CharField()
    refresh = serializers.CharField()


class CliTokenView(APIView):
    """Exchange an approved kippo-cli login for a JWT pair (public: the code and its verifier are the credentials)."""

    authentication_classes = []
    permission_classes = [AllowAny]

    @extend_schema(
        tags=["auth"],
        summary="Exchange a kippo-cli login code for JWT tokens",
        description="Takes the code from the kippo-cli approval page and the verifier kippo-cli kept, and returns a JWT token pair.",
        request=CliTokenRequestSerializer,
        responses=CliTokenSerializer,
        auth=[],  # No authentication required
    )
    def post(self, request: Request) -> Response:
        serializer = CliTokenRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = self._get_approved_user(**serializer.validated_data)
        if not user:
            raise PermissionDenied("Invalid or expired kippo-cli login. Run `kippo-cli login` again.")
        refresh = RefreshToken.for_user(user)
        return Response({"username": user.username, "access": str(refresh.access_token), "refresh": str(refresh)})

    @staticmethod
    def _get_approved_user(code: str, code_verifier: str) -> KippoUser | None:
        try:
            approval = signing.loads(code, salt=CODE_SALT, max_age=CODE_MAX_AGE_SECONDS)
        except signing.BadSignature:  # includes SignatureExpired
            return None
        if not hmac.compare_digest(approval["code_challenge"].encode(), get_code_challenge(code_verifier).encode()):
            return None
        return KippoUser.objects.filter(pk=approval["user_id"], is_active=True).first()
