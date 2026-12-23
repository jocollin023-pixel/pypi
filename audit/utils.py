import logging

from .models import AuditEvent

logger = logging.getLogger("hub.audit")


def log_event(action, request=None, user=None, success=True, message="", repository=None, package=None,
              package_name="", version="", filename="", target_user=None, via_token=False, ip=None, **extra):
    """Record an audit event. Never raises: auditing must not break the request."""
    try:
        if user is None and request is not None:
            req_user = getattr(request, "user", None)
            if req_user is not None and req_user.is_authenticated:
                user = req_user
        if request is not None:
            ip = ip or getattr(request, "client_ip", None) or request.META.get("REMOTE_ADDR")
            ua = request.META.get("HTTP_USER_AGENT", "")[:300]
        else:
            ua = ""
        if package is not None:
            repository = repository or package.repository
            package_name = package_name or package.name
        actor_name = extra.pop("actor_name", "")
        if user is not None and getattr(user, "pk", None):
            actor_name = user.username
        else:
            user = None
        return AuditEvent.objects.create(
            action=action,
            category=AuditEvent.category_for(action),
            success=success,
            actor=user,
            actor_name=actor_name[:150],
            ip=ip or None,
            user_agent=ua,
            via_token=via_token,
            repository=repository,
            package=package,
            package_name=package_name[:214],
            version=(version or "")[:128],
            filename=(filename or "")[:255],
            target_user=target_user,
            message=(message or "")[:500],
            extra=extra,
        )
    except Exception:  # pragma: no cover - defensive
        logger.exception("Failed to write audit event %s", action)
        return None
