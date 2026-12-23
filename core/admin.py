from django.contrib import admin

from .models import BlockedIP, SiteSettings, TrafficAlert

admin.site.register(SiteSettings)


@admin.register(BlockedIP)
class BlockedIPAdmin(admin.ModelAdmin):
    list_display = ("network", "scope", "reason", "automatic", "created_at", "expires_at")
    list_filter = ("scope", "automatic")


@admin.register(TrafficAlert)
class TrafficAlertAdmin(admin.ModelAdmin):
    list_display = ("created_at", "ip", "kind", "count", "threshold", "auto_blocked", "acknowledged")
    list_filter = ("kind", "acknowledged", "auto_blocked")
