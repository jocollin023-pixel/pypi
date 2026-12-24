from django.conf import settings
from django.db import models
from django.utils.translation import gettext_lazy as _


class AuditEvent(models.Model):
    # Authentication
    LOGIN = "login"
    LOGIN_FAILED = "login_failed"
    LOGOUT = "logout"
    REGISTER = "register"
    PASSWORD_CHANGE = "password_change"
    PASSWORD_RESET_REQUEST = "password_reset_request"
    PASSWORD_RESET = "password_reset"
    TOKEN_CREATED = "token_created"
    TOKEN_REVOKED = "token_revoked"
    TOKEN_AUTH_FAILED = "token_auth_failed"
    # Packages
    UPLOAD = "upload"
    UPLOAD_REJECTED = "upload_rejected"
    DOWNLOAD = "download"
    DOWNLOAD_DENIED = "download_denied"
    PACKAGE_DELETED = "package_deleted"
    VERSION_DELETED = "version_deleted"
    VERSION_YANKED = "version_yanked"
    MAINTAINER_CHANGED = "maintainer_changed"
    PACKAGE_RENAMED = "package_renamed"
    VERSION_APPROVED = "version_approved"
    VERSION_REJECTED = "version_rejected"
    IMPORT = "import"
    # Administration / security
    USER_SUSPENDED = "user_suspended"
    USER_UNSUSPENDED = "user_unsuspended"
    USER_UPDATED = "user_updated"
    IP_BLOCKED = "ip_blocked"
    IP_UNBLOCKED = "ip_unblocked"
    IP_AUTO_BLOCKED = "ip_auto_blocked"
    TRAFFIC_ALERT = "traffic_alert"
    DOWNLOADS_BLOCKED = "downloads_blocked"
    DOWNLOADS_UNBLOCKED = "downloads_unblocked"
    SETTINGS_CHANGED = "settings_changed"
    REPOSITORY_CHANGED = "repository_changed"

    CATEGORIES = {
        "auth": {LOGIN, LOGIN_FAILED, LOGOUT, REGISTER, PASSWORD_CHANGE, PASSWORD_RESET_REQUEST, PASSWORD_RESET,
                 TOKEN_CREATED, TOKEN_REVOKED, TOKEN_AUTH_FAILED},
        "package": {UPLOAD, UPLOAD_REJECTED, PACKAGE_DELETED, VERSION_DELETED, VERSION_YANKED, MAINTAINER_CHANGED,
                    IMPORT, PACKAGE_RENAMED, VERSION_APPROVED, VERSION_REJECTED},
        "download": {DOWNLOAD, DOWNLOAD_DENIED},
        "admin": {USER_SUSPENDED, USER_UNSUSPENDED, USER_UPDATED, IP_BLOCKED, IP_UNBLOCKED, IP_AUTO_BLOCKED,
                  TRAFFIC_ALERT, DOWNLOADS_BLOCKED, DOWNLOADS_UNBLOCKED, SETTINGS_CHANGED, REPOSITORY_CHANGED},
    }

    action = models.CharField(max_length=40, db_index=True)
    category = models.CharField(max_length=16, db_index=True)
    success = models.BooleanField(default=True)

    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                              related_name="audit_events")
    actor_name = models.CharField(max_length=150, blank=True)
    ip = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.CharField(max_length=300, blank=True)
    via_token = models.BooleanField(default=False)

    repository = models.ForeignKey("registry.Repository", null=True, blank=True, on_delete=models.SET_NULL)
    package = models.ForeignKey("registry.Package", null=True, blank=True, on_delete=models.SET_NULL)
    package_name = models.CharField(max_length=214, blank=True)
    version = models.CharField(max_length=128, blank=True)
    filename = models.CharField(max_length=255, blank=True)
    target_user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                    related_name="+")

    message = models.CharField(max_length=500, blank=True)
    extra = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["action", "created_at"]),
            models.Index(fields=["ip", "created_at"]),
            models.Index(fields=["package", "action", "created_at"]),
        ]

    def __str__(self):
        return f"{self.created_at:%Y-%m-%d %H:%M:%S} {self.action} {self.actor_name or '-'}"

    @classmethod
    def category_for(cls, action):
        for cat, actions in cls.CATEGORIES.items():
            if action in actions:
                return cat
        return "other"

    LABELS = {
        LOGIN: _("login"), LOGIN_FAILED: _("login failed"), LOGOUT: _("logout"), REGISTER: _("registered"),
        PASSWORD_CHANGE: _("password changed"), PASSWORD_RESET_REQUEST: _("password reset requested"),
        PASSWORD_RESET: _("password reset"), TOKEN_CREATED: _("API key created"), TOKEN_REVOKED: _("API key revoked"),
        TOKEN_AUTH_FAILED: _("API key rejected"), UPLOAD: _("upload"), UPLOAD_REJECTED: _("upload rejected"),
        DOWNLOAD: _("download"), DOWNLOAD_DENIED: _("download denied"), PACKAGE_DELETED: _("package deleted"),
        VERSION_DELETED: _("version deleted"), VERSION_YANKED: _("version yanked"),
        MAINTAINER_CHANGED: _("maintainers changed"), PACKAGE_RENAMED: _("package renamed"),
        VERSION_APPROVED: _("version approved"), VERSION_REJECTED: _("version rejected"), IMPORT: _("import"),
        USER_SUSPENDED: _("user suspended"), USER_UNSUSPENDED: _("user reinstated"), USER_UPDATED: _("user updated"),
        IP_BLOCKED: _("IP blocked"), IP_UNBLOCKED: _("IP unblocked"), IP_AUTO_BLOCKED: _("IP blocked automatically"),
        TRAFFIC_ALERT: _("traffic alert"), DOWNLOADS_BLOCKED: _("downloads blocked"),
        DOWNLOADS_UNBLOCKED: _("downloads allowed"), SETTINGS_CHANGED: _("settings changed"),
        REPOSITORY_CHANGED: _("repository changed"),
    }

    @property
    def label(self):
        return self.LABELS.get(self.action) or self.action.replace("_", " ")
