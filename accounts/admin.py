from django.contrib import admin
from django.contrib.auth.admin import UserAdmin

from .models import User


@admin.register(User)
class HubUserAdmin(UserAdmin):
    list_display = ("username", "email", "is_staff", "is_suspended", "download_blocked", "date_joined")
    list_filter = UserAdmin.list_filter + ("is_suspended", "download_blocked")
    fieldsets = UserAdmin.fieldsets + (
        ("Hub", {"fields": ("bio", "website", "location", "is_suspended", "suspended_reason", "suspended_at",
                            "download_blocked")}),
    )
