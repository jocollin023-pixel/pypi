from django.conf import settings
from django.db import models
from django.urls import reverse
from django.utils.translation import gettext, gettext_noop
from django.utils.translation import gettext_lazy as _


class Category(models.Model):
    name = models.CharField(max_length=80)
    slug = models.SlugField(unique=True)
    description = models.CharField(max_length=255, blank=True)
    order = models.PositiveIntegerField(default=0)
    staff_only_posting = models.BooleanField(default=False, help_text=_("Only staff may start topics (e.g. news)."))

    class Meta:
        ordering = ["order", "name"]
        verbose_name_plural = _("categories")

    # The default categories (forum/migrations/0002) are shown in the site language; ones an administrator
    # created or renamed are shown as written.
    DEFAULT_TEXT = {t: t for t in (
        gettext_noop("Announcements"), gettext_noop("News from the administrators."),
        gettext_noop("General discussion"), gettext_noop("Anything about the hub and packaging."),
        gettext_noop("Python packages"), gettext_noop("pip, wheels, twine and Python packaging questions."),
        gettext_noop("Node packages"), gettext_noop("npm, publishing and Node.js packaging questions."),
        gettext_noop("Help & support"), gettext_noop("Problems installing or publishing? Ask here."),
    )}

    def __str__(self):
        return self.name

    @property
    def label(self):
        return gettext(self.name) if self.name in self.DEFAULT_TEXT else self.name

    @property
    def about(self):
        return gettext(self.description) if self.description in self.DEFAULT_TEXT else self.description

    def get_absolute_url(self):
        return reverse("forum:category", args=[self.slug])


class Topic(models.Model):
    category = models.ForeignKey(Category, on_delete=models.CASCADE, related_name="topics")
    title = models.CharField(max_length=200)
    author = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="topics")
    package = models.ForeignKey("registry.Package", null=True, blank=True, on_delete=models.SET_NULL,
                                related_name="forum_topics")
    pinned = models.BooleanField(default=False)
    locked = models.BooleanField(default=False)
    views = models.PositiveIntegerField(default=0)
    reply_count = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-pinned", "-updated_at"]

    def __str__(self):
        return self.title

    def get_absolute_url(self):
        return reverse("forum:topic", args=[self.pk])


class Post(models.Model):
    topic = models.ForeignKey(Topic, on_delete=models.CASCADE, related_name="posts")
    author = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="posts")
    body = models.TextField(max_length=20000)
    created_at = models.DateTimeField(auto_now_add=True)
    edited_at = models.DateTimeField(null=True, blank=True)
    is_removed = models.BooleanField(default=False)

    class Meta:
        ordering = ["created_at"]

    def __str__(self):
        return f"Post {self.pk} in {self.topic}"
