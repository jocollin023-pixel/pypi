from django.contrib import admin

from .models import APIToken


@admin.register(APIToken)
class APITokenAdmin(admin.ModelAdmin):
    list_display = ("name", "user", "prefix", "scope", "repository", "created_at", "expires_at", "revoked_at",
                    "last_used_at")
    list_filter = ("scope", "repository")
    search_fields = ("name", "prefix", "user__username")
    readonly_fields = ("key_hash", "prefix", "last_used_at", "last_used_ip", "use_count")
