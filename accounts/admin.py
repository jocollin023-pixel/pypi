from django.contrib import admin
from django.contrib.auth.admin import UserAdmin

from .models import User


@admin.register(User)
class HubUserAdmin(UserAdmin):
    list_display = ("username", "name", "phone", "is_staff", "is_suspended", "download_blocked", "date_joined")
    list_filter = UserAdmin.list_filter + ("is_suspended", "download_blocked")
    search_fields = ("username", "name", "phone")
    fieldsets = (
        (None, {"fields": ("username", "password")}),
        ("Personal info", {"fields": ("name", "phone", "avatar", "bio", "website", "location")}),
        ("Permissions", {"fields": ("is_active", "is_staff", "is_superuser", "groups", "user_permissions")}),
        ("Hub", {"fields": ("is_suspended", "suspended_reason", "suspended_at", "download_blocked",
                            "upload_blocked")}),
        ("Important dates", {"fields": ("last_login", "date_joined")}),
    )
    add_fieldsets = (
        (None, {"classes": ("wide",), "fields": ("username", "name", "phone", "password1", "password2")}),
    )
