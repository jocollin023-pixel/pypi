from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from datetime import timedelta

from django.db.models import Count, F, OuterRef, Q, Subquery
from django.http import HttpResponse, HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST
from django.utils.translation import gettext_lazy as _

from core.markdown import render_markdown
from registry.models import Package

from .models import Category, Post, Topic


MARKDOWN_HELP = _("Markdown supported: **bold**, *italic*, `code`, ```code blocks```, [links](https://...), lists, > quotes, tables.")


@login_required
@require_POST
def preview(request):
    """Render Markdown for the editor's Preview tab."""
    return HttpResponse(render_markdown(request.POST.get("body", "")[:20000], hard_breaks=True))


class CategoryField(forms.ModelChoiceField):
    def label_from_instance(self, obj):
        return obj.label


class TopicForm(forms.Form):
    category = CategoryField(queryset=Category.objects.none(), empty_label=None, label=_("Category"))
    title = forms.CharField(max_length=200, label=_("Title"))
    body = forms.CharField(widget=forms.Textarea(attrs={"rows": 10, "data-markdown": "1"}), max_length=20000,
                           label=_("Text"), help_text=MARKDOWN_HELP)
    package = forms.CharField(required=False, max_length=214, label=_("Package"),
                              help_text=_("Optional: name of a package this topic is about."))


class ReplyForm(forms.Form):
    body = forms.CharField(widget=forms.Textarea(attrs={"rows": 6, "data-markdown": "1"}), max_length=20000,
                           label=_("Your reply"), help_text=MARKDOWN_HELP)


NEW_DAYS = 7          # topics younger than this get a "new" badge
ANNOUNCEMENTS_SHOWN = 3
TOPICS_PER_PAGE = 20


def postable_categories(user):
    if not user.is_authenticated:
        return Category.objects.none()
    qs = Category.objects.all()
    return qs if user.is_staff else qs.filter(staff_only_posting=False)


def forum_context(request, active="", **extra):
    """Context shared by every forum page: the category sidebar."""
    return {
        "sidebar_categories": Category.objects.annotate(topic_count=Count("topics")),
        "active_category": active,
        "new_since": timezone.now() - timedelta(days=NEW_DAYS),
        **extra,
    }


def topic_list(qs):
    return qs.select_related("category", "author", "package__repository")


def first_post_body():
    return Subquery(Post.objects.filter(topic=OuterRef("pk"), is_removed=False)
                    .order_by("created_at").values("body")[:1])


def search_topics(qs, q):
    return qs.filter(Q(title__icontains=q) | Q(posts__body__icontains=q, posts__is_removed=False)).distinct()


def index(request):
    q = request.GET.get("q", "").strip()
    sort = "active" if request.GET.get("sort") == "active" else "new"
    if q:
        page = Paginator(topic_list(search_topics(Topic.objects.all(), q)).order_by("-updated_at"),
                         TOPICS_PER_PAGE).get_page(request.GET.get("page"))
        return render(request, "forum/index.html", forum_context(request, q=q, page=page))

    announcement_cats = Category.objects.filter(staff_only_posting=True)
    announcements = (topic_list(Topic.objects.filter(category__in=announcement_cats))
                     .annotate(first_body=first_post_body()).order_by("-pinned", "-created_at")[:ANNOUNCEMENTS_SHOWN])
    discussions = topic_list(Topic.objects.exclude(category__in=announcement_cats))
    discussions = discussions.order_by("-updated_at" if sort == "active" else "-created_at")
    page = Paginator(discussions, TOPICS_PER_PAGE).get_page(request.GET.get("page"))
    return render(request, "forum/index.html", forum_context(
        request, announcements=announcements if page.number == 1 else [],
        announcement_category=announcement_cats.first(), page=page, sort=sort))


def category(request, slug):
    cat = get_object_or_404(Category, slug=slug)
    qs = topic_list(cat.topics.all())
    q = request.GET.get("q", "").strip()
    if q:
        qs = search_topics(qs, q)
    page = Paginator(qs, TOPICS_PER_PAGE).get_page(request.GET.get("page"))
    return render(request, "forum/category.html", forum_context(request, cat.slug, category=cat, page=page, q=q))


def topic(request, pk):
    t = get_object_or_404(Topic.objects.select_related("category", "author", "package__repository"), pk=pk)
    Topic.objects.filter(pk=pk).update(views=F("views") + 1)
    posts = Paginator(t.posts.select_related("author"), 30).get_page(request.GET.get("page"))
    form = ReplyForm()
    if request.method == "POST":
        if not request.user.is_authenticated:
            return redirect("accounts:login")
        if t.locked and not request.user.is_staff:
            messages.error(request, _("This topic is locked."))
            return redirect(t)
        form = ReplyForm(request.POST)
        if form.is_valid():
            Post.objects.create(topic=t, author=request.user, body=form.cleaned_data["body"])
            Topic.objects.filter(pk=pk).update(reply_count=F("reply_count") + 1, updated_at=timezone.now())
            last_page = Paginator(t.posts.all(), 30).num_pages
            return redirect(f"{t.get_absolute_url()}?page={last_page}#bottom")
    items = list(posts)
    opener = items[0] if posts.number == 1 and items else None   # the topic's first post, shown on its own
    replies = items[1:] if opener else items
    return render(request, "forum/topic.html", forum_context(request, t.category.slug, topic=t, posts=posts,
                                                             opener=opener, replies=replies, form=form))


@login_required
def new_topic(request, slug=None):
    allowed = postable_categories(request.user)
    cat = None
    if slug:
        cat = get_object_or_404(Category, slug=slug)
        if not allowed.filter(pk=cat.pk).exists():
            messages.error(request, _("Only staff can start topics in this category."))
            return redirect(cat)
    else:
        cat = allowed.filter(slug=request.GET.get("category", "")).first() or \
              allowed.filter(slug="general").first() or allowed.first()
    initial = {"package": request.GET.get("package", ""), "category": cat}
    form = TopicForm(request.POST or None, initial=initial)
    form.fields["category"].queryset = allowed
    if slug:
        form.fields["category"].disabled = True   # the category comes from the URL
    if request.method == "POST" and form.is_valid():
        pkg = None
        pkg_name = form.cleaned_data["package"].strip()
        if pkg_name:
            pkg = Package.objects.filter(Q(name__iexact=pkg_name) | Q(normalized_name__iexact=pkg_name)).first()
        t = Topic.objects.create(category=form.cleaned_data["category"], title=form.cleaned_data["title"],
                                 author=request.user, package=pkg)
        Post.objects.create(topic=t, author=request.user, body=form.cleaned_data["body"])
        return redirect(t)
    return render(request, "forum/new_topic.html", forum_context(request, cat.slug if cat else "", category=cat,
                                                                 form=form))


@login_required
def edit_post(request, pk):
    post = get_object_or_404(Post, pk=pk)
    if post.author != request.user and not request.user.is_staff:
        return HttpResponseForbidden()
    form = ReplyForm(request.POST or None, initial={"body": post.body})
    if request.method == "POST" and form.is_valid():
        post.body = form.cleaned_data["body"]
        post.edited_at = timezone.now()
        post.save()
        return redirect(post.topic)
    return render(request, "forum/edit_post.html", forum_context(request, post.topic.category.slug, post=post,
                                                                 form=form))


@login_required
@require_POST
def moderate(request, pk):
    t = get_object_or_404(Topic, pk=pk)
    action = request.POST.get("action")
    if action == "remove_post":
        post = get_object_or_404(Post, pk=request.POST.get("post_id"), topic=t)
        if post.author == request.user or request.user.is_staff:
            post.is_removed = True
            post.save(update_fields=["is_removed"])
        return redirect(t)
    if not request.user.is_staff:
        return HttpResponseForbidden()
    if action == "pin":
        t.pinned = not t.pinned
    elif action == "lock":
        t.locked = not t.locked
    elif action == "delete":
        cat = t.category
        t.delete()
        messages.success(request, _("Topic deleted."))
        return redirect(cat)
    t.save()
    return redirect(t)
