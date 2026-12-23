from django.contrib import admin

from .models import (Dependency, ImportJob, Package, PackageFile, PackageMaintainer, PackageVersion, Repository,
                     RepositoryMember)


class MemberInline(admin.TabularInline):
    model = RepositoryMember
    extra = 0


@admin.register(Repository)
class RepositoryAdmin(admin.ModelAdmin):
    list_display = ("name", "slug", "ecosystem", "is_private", "allow_uploads", "allow_downloads")
    inlines = [MemberInline]


class MaintainerInline(admin.TabularInline):
    model = PackageMaintainer
    extra = 0


@admin.register(Package)
class PackageAdmin(admin.ModelAdmin):
    list_display = ("name", "repository", "download_count", "download_blocked", "updated_at")
    list_filter = ("repository", "download_blocked")
    search_fields = ("name", "summary")
    inlines = [MaintainerInline]


class FileInline(admin.TabularInline):
    model = PackageFile
    extra = 0
    readonly_fields = ("filename", "size", "sha256", "download_count")


class DependencyInline(admin.TabularInline):
    model = Dependency
    extra = 0


@admin.register(PackageVersion)
class PackageVersionAdmin(admin.ModelAdmin):
    list_display = ("package", "version", "yanked", "created_at", "download_count")
    search_fields = ("package__name", "version")
    inlines = [FileInline, DependencyInline]


admin.site.register(ImportJob)
