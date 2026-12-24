"""PEP 503 simple repository + twine-compatible legacy upload API."""
from django.http import Http404, HttpResponse, HttpResponseNotAllowed
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils.html import escape
from django.utils.translation import gettext as _
from django.views.decorators.csrf import csrf_exempt

from audit.models import AuditEvent
from audit.utils import log_event
from tokens.auth import authenticate_request

from .missing import record_request
from .models import PYTHON, Package, PackageFile, Repository, normalize_name
from .services import PublishError, check_read, publish_python_file, rename_note, serve_package_file
from .versioning import sort_versions


TEXT = "text/plain; charset=utf-8"


def _reason(message):
    """HTTP reason phrase (pip and twine show it). The status line only carries Latin-1: a translated
    message that does not fit is left out, and the standard phrase is used; the body still has it."""
    phrase = message[:120].replace("\n", " ").replace("\r", " ")
    try:
        phrase.encode("latin-1")
    except UnicodeEncodeError:
        return None
    return phrase


def _repo(slug):
    return get_object_or_404(Repository, slug=slug, ecosystem=PYTHON)


def _denied(decision):
    resp = HttpResponse(decision.message + "\n", status=decision.status, content_type=TEXT)
    if decision.status == 401:
        resp["WWW-Authenticate"] = 'Basic realm="Python & Node Hub"'
    # pip shows the HTTP reason phrase; make it useful.
    resp.reason_phrase = _reason(decision.message)
    return resp


def _html(body, title):
    return HttpResponse(
        "<!DOCTYPE html>\n<html><head><meta name=\"pypi:repository-version\" content=\"1.0\">"
        f"<title>{escape(title)}</title></head><body>\n<h1>{escape(title)}</h1>\n{body}</body></html>\n",
        content_type="text/html; charset=utf-8",
    )


def simple_index(request, repo):
    repository = _repo(repo)
    decision = check_read(authenticate_request(request), repository, install=True)
    if not decision.allowed:
        return _denied(decision)
    names = Package.objects.filter(repository=repository).public().values_list("name", "normalized_name")
    links = "".join(
        f'<a href="{reverse("pypi:simple_project", args=[repo, norm])}">{escape(name)}</a><br/>\n'
        for name, norm in names
    )
    return _html(links, "Simple index")


def simple_project(request, repo, name):
    repository = _repo(repo)
    normalized = normalize_name(PYTHON, name)
    if normalized != name:
        return redirect("pypi:simple_project", repo=repo, name=normalized, permanent=True)
    decision = check_read(authenticate_request(request), repository, install=True)
    if not decision.allowed:
        return _denied(decision)
    package = Package.objects.filter(repository=repository, normalized_name=normalized).first()
    if package is None:
        record_request(request, repository, name)
        raise Http404("No such project")
    rows = []
    versions = sort_versions(list(package.versions.filter(approved=True).prefetch_related("files")), PYTHON)
    if not versions:
        raise Http404("No such project")
    for v in versions:
        for f in v.files.all():
            url = reverse("pypi:download", args=[repo, normalized, f.filename])
            attrs = ""
            if v.requires_python:
                attrs += f' data-requires-python="{escape(v.requires_python)}"'
            if v.yanked:
                attrs += f' data-yanked="{escape(v.yanked_reason)}"'
            rows.append(f'<a href="{url}#sha256={f.sha256}"{attrs}>{escape(f.filename)}</a><br/>\n')
    return _html("".join(rows), f"Links for {package.name}")


def download(request, repo, name, filename):
    repository = _repo(repo)
    pf = (PackageFile.objects.select_related("version__package__repository")
          .filter(repository=repository, filename=filename).first())
    if pf is None:
        raise Http404("No such file")
    resp, decision = serve_package_file(request, authenticate_request(request), pf, install=True)
    return resp if resp is not None else _denied(decision)


@csrf_exempt
def upload(request, repo):
    """twine upload --repository-url https://host/python/<repo>/legacy/"""
    if request.method != "POST":
        return HttpResponseNotAllowed(["POST"])
    repository = _repo(repo)
    identity = authenticate_request(request, allow_session=False)
    if identity.error or identity.user is None:
        resp = HttpResponse((identity.error or "Authentication required") + "\n", status=401,
                            content_type=TEXT)
        resp["WWW-Authenticate"] = 'Basic realm="Python & Node Hub"'
        return resp

    action = request.POST.get(":action", "file_upload")
    if action != "file_upload":
        return HttpResponse(_("Unsupported action %(action)r") % {"action": action} + "\n", status=400, content_type=TEXT)
    content = request.FILES.get("content")
    if content is None:
        return HttpResponse(_("Missing 'content' file field") + "\n", status=400, content_type=TEXT)
    try:
        pf = publish_python_file(repository, content, content.name, identity, request=request, form=request.POST)
    except PublishError as exc:
        log_event(AuditEvent.UPLOAD_REJECTED, request=request, user=identity.user, success=False,
                  repository=repository, package_name=request.POST.get("name", ""),
                  version=request.POST.get("version", ""), filename=content.name, message=exc.message,
                  via_token=identity.via_token)
        resp = HttpResponse(exc.message + "\n", status=exc.status, content_type=TEXT)
        resp.reason_phrase = _reason(exc.message)
        return resp
    note = rename_note(pf)
    return HttpResponse(_("OK: stored %(file)s") % {"file": pf.filename} + (f" ({note})" if note else "") + "\n",
                        content_type=TEXT)
