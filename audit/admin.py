from django.contrib import admin

from .models import AuditEvent


@admin.register(AuditEvent)
class AuditEventAdmin(admin.ModelAdmin):
    list_display = ("created_at", "action", "success", "actor_name", "ip", "package_name", "version", "message")
    list_filter = ("category", "action", "success")
    search_fields = ("actor_name", "ip", "package_name", "message")
    date_hierarchy = "created_at"

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False
