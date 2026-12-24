from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import F, Q
from django.http import HttpResponse, HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from core.markdown import render_markdown
from registry.models import Package

from .models import Category, Post, Topic


MARKDOWN_HELP = "Markdown supported: **bold**, *italic*, `code`, ```code blocks```, [links](https://...), lists, > quotes, tables."


@login_required
@require_POST
def preview(request):
    """Render Markdown for the editor's Preview tab."""
    return HttpResponse(render_markdown(request.POST.get("body", "")[:20000], hard_breaks=True))


class TopicForm(forms.Form):
    title = forms.CharField(max_length=200)
    body = forms.CharField(widget=forms.Textarea(attrs={"rows": 10, "data-markdown": "1"}), max_length=20000,
                           help_text=MARKDOWN_HELP)
    package = forms.CharField(required=False, max_length=214,
                              help_text="Optional: name of a package this topic is about.")


class ReplyForm(forms.Form):
    body = forms.CharField(widget=forms.Textarea(attrs={"rows": 6, "data-markdown": "1"}), max_length=20000,
                           label="Your reply", help_text=MARKDOWN_HELP)


def index(request):
    categories = []
    for c in Category.objects.all():
        last = c.topics.select_related("author").order_by("-updated_at").first()
        categories.append({"category": c, "topic_count": c.topics.count(), "last": last})
    recent = Topic.objects.select_related("category", "author").order_by("-updated_at")[:10]
    return render(request, "forum/index.html", {"categories": categories, "recent": recent})


def category(request, slug):
    cat = get_object_or_404(Category, slug=slug)
    qs = cat.topics.select_related("author", "package__repository")
    q = request.GET.get("q", "").strip()
    if q:
        qs = qs.filter(Q(title__icontains=q) | Q(posts__body__icontains=q)).distinct()
    page = Paginator(qs, 25).get_page(request.GET.get("page"))
    return render(request, "forum/category.html", {"category": cat, "page": page, "q": q})


def topic(request, pk):
    t = get_object_or_404(Topic.objects.select_related("category", "author", "package__repository"), pk=pk)
    Topic.objects.filter(pk=pk).update(views=F("views") + 1)
    posts = Paginator(t.posts.select_related("author"), 30).get_page(request.GET.get("page"))
    form = ReplyForm()
    if request.method == "POST":
        if not request.user.is_authenticated:
            return redirect("accounts:login")
        if t.locked and not request.user.is_staff:
            messages.error(request, "This topic is locked.")
            return redirect(t)
        form = ReplyForm(request.POST)
        if form.is_valid():
            Post.objects.create(topic=t, author=request.user, body=form.cleaned_data["body"])
            Topic.objects.filter(pk=pk).update(reply_count=F("reply_count") + 1, updated_at=timezone.now())
            last_page = Paginator(t.posts.all(), 30).num_pages
            return redirect(f"{t.get_absolute_url()}?page={last_page}#bottom")
    return render(request, "forum/topic.html", {"topic": t, "posts": posts, "form": form})


@login_required
def new_topic(request, slug):
    cat = get_object_or_404(Category, slug=slug)
    if cat.staff_only_posting and not request.user.is_staff:
        messages.error(request, "Only staff can start topics in this category.")
        return redirect(cat)
    initial = {"package": request.GET.get("package", "")}
    form = TopicForm(request.POST or None, initial=initial)
    if request.method == "POST" and form.is_valid():
        pkg = None
        pkg_name = form.cleaned_data["package"].strip()
        if pkg_name:
            pkg = Package.objects.filter(Q(name__iexact=pkg_name) | Q(normalized_name__iexact=pkg_name)).first()
        t = Topic.objects.create(category=cat, title=form.cleaned_data["title"], author=request.user, package=pkg)
        Post.objects.create(topic=t, author=request.user, body=form.cleaned_data["body"])
        return redirect(t)
    return render(request, "forum/new_topic.html", {"category": cat, "form": form})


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
    return render(request, "forum/edit_post.html", {"post": post, "form": form})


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
        messages.success(request, "Topic deleted.")
        return redirect(cat)
    t.save()
    return redirect(t)
