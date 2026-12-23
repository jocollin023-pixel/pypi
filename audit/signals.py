from django.contrib.auth.signals import user_logged_in, user_logged_out, user_login_failed
from django.dispatch import receiver

from .models import AuditEvent
from .utils import log_event


@receiver(user_logged_in)
def on_login(sender, request, user, **kwargs):
    log_event(AuditEvent.LOGIN, request=request, user=user)


@receiver(user_logged_out)
def on_logout(sender, request, user, **kwargs):
    if user is not None:
        log_event(AuditEvent.LOGOUT, request=request, user=user)


@receiver(user_login_failed)
def on_login_failed(sender, credentials, request=None, **kwargs):
    log_event(AuditEvent.LOGIN_FAILED, request=request, success=False,
              actor_name=str(credentials.get("username", ""))[:150],
              message="Invalid credentials")
