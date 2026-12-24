"""Authentication of registry clients (pip, twine, npm, curl).

Supported headers:
  Authorization: Bearer <token>          (npm, curl)
  Authorization: Token <token>
  Authorization: Basic base64(user:token) (pip/twine; user is usually "__token__")

A browser session is also accepted for web downloads.
"""
import base64
from dataclasses import dataclass

from django.utils.translation import gettext as _

from audit.models import AuditEvent
from audit.utils import log_event

from .models import TOKEN_PREFIX, APIToken


@dataclass
class Identity:
    user: object = None
    token: APIToken = None
    error: str = ""  # set when credentials were supplied but rejected

    @property
    def authenticated(self):
        return self.user is not None

    @property
    def via_token(self):
        return self.token is not None


def _extract_raw_token(request):
    header = request.META.get("HTTP_AUTHORIZATION", "")
    if not header:
        return None, None
    try:
        kind, value = header.split(None, 1)
    except ValueError:
        return None, "Malformed Authorization header"
    kind = kind.lower()
    if kind in ("bearer", "token"):
        return value.strip(), None
    if kind == "basic":
        try:
            decoded = base64.b64decode(value.strip()).decode("utf-8")
        except Exception:
            return None, "Malformed Basic credentials"
        username, _sep, password = decoded.partition(":")
        if password.startswith(TOKEN_PREFIX):
            return password, None
        if username.startswith(TOKEN_PREFIX):
            return username, None
        return None, "Basic auth requires an API key as the password (username __token__)"
    return None, "Unsupported Authorization scheme"


def authenticate_request(request, allow_session=True):
    """Resolve who is making the request. Cached on the request object."""
    cached = getattr(request, "_hub_identity", None)
    if cached is not None:
        return cached

    raw, error = _extract_raw_token(request)
    identity = Identity()
    if raw:
        token = APIToken.lookup(raw)
        if token is None:
            identity.error = _("Invalid API key")
        elif token.is_revoked:
            identity.error = _("API key has been revoked")
        elif token.is_expired:
            identity.error = _("API key has expired")
        elif not token.user.is_active or token.user.is_suspended:
            identity.error = _("Account is suspended or inactive")
        else:
            identity = Identity(user=token.user, token=token)
            token.touch(getattr(request, "client_ip", None))
        if identity.error:
            log_event(AuditEvent.TOKEN_AUTH_FAILED, request=request, success=False, message=identity.error,
                      user=token.user if token else None, actor_name=(raw[:12] + "…"))
    elif error:
        identity.error = error
    elif allow_session:
        user = getattr(request, "user", None)
        if user is not None and user.is_authenticated and user.can_act:
            identity = Identity(user=user)

    request._hub_identity = identity
    return identity
