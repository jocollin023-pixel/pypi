"""Safe Markdown rendering for package descriptions (READMEs) and forum posts.

Markdown is converted with Python-Markdown (tables, fenced code, footnotes, definition lists) and the HTML
is then cleaned with nh3: only a fixed set of tags and attributes survives, links get rel="nofollow noopener
noreferrer", and javascript:/data: URLs are dropped. Raw HTML in the source is allowed through the same
filter, as on PyPI and npm (READMEs often use <details>, <img>, <br>).
"""
import hashlib
import re
import xml.etree.ElementTree as etree

import markdown
import nh3
from django.core.cache import cache
from django.utils.safestring import mark_safe
from markdown.extensions import Extension
from markdown.inlinepatterns import InlineProcessor

ALLOWED_TAGS = {
    "a", "abbr", "b", "blockquote", "br", "code", "dd", "del", "details", "div", "dl", "dt", "em",
    "h1", "h2", "h3", "h4", "h5", "h6", "hr", "i", "img", "ins", "kbd", "li", "ol", "p", "pre", "q",
    "s", "samp", "small", "span", "strong", "sub", "summary", "sup", "table", "tbody", "td", "tfoot", "th",
    "thead", "tr", "u", "ul", "picture", "source", "aside",
}
ALLOWED_ATTRIBUTES = {
    "a": {"href", "title", "id", "name"},
    "img": {"src", "alt", "title", "width", "height", "align"},
    "source": {"srcset", "media", "type"},
    "abbr": {"title"},
    "th": {"align", "colspan", "rowspan", "style"},
    "td": {"align", "colspan", "rowspan", "style"},
    "p": {"align", "class"}, "div": {"align", "class"}, "aside": {"class"}, "h1": {"align", "id"}, "h2": {"id"}, "h3": {"id"}, "h4": {"id"},
    "code": {"class"}, "pre": {"class"}, "span": {"class"},
    "ol": {"start"}, "li": {"id"}, "sup": {"id"}, "details": {"open"},
}
URL_SCHEMES = {"http", "https", "mailto"}

_URL_RE = r"(?<![\w/\"'=(\[<])((?:https?://|www\.)[^\s<>\"'`]+[^\s<>\"'`.,;:!?)\]])"


class _AutolinkProcessor(InlineProcessor):
    def handleMatch(self, m, data):
        url = m.group(1)
        el = etree.Element("a")
        el.set("href", url if url.startswith("http") else "http://" + url)
        el.text = url
        return el, m.start(0), m.end(0)


class _AutolinkExtension(Extension):
    """Turn bare URLs into links (GitHub-style), outside code spans."""

    def extendMarkdown(self, md):
        md.inlinePatterns.register(_AutolinkProcessor(_URL_RE, md), "bare_autolink", 105)


_TASK_RE = re.compile(r"<li>\[( |x|X)\] ")


def _render(text, hard_breaks):
    extensions = ["extra", "sane_lists", _AutolinkExtension()]
    if hard_breaks:
        extensions.append("nl2br")
    html = markdown.markdown(text, extensions=extensions, output_format="html")
    html = _TASK_RE.sub(lambda m: "<li>%s " % ("\u2611" if m.group(1) != " " else "\u2610"), html)  # task lists
    return nh3.clean(html, tags=ALLOWED_TAGS, attributes=ALLOWED_ATTRIBUTES, url_schemes=URL_SCHEMES,
                     link_rel="nofollow noopener noreferrer", strip_comments=True)


def render_markdown(text, hard_breaks=False):
    """Markdown -> sanitised HTML (marked safe). Cached, because READMEs can be long."""
    text = text or ""
    if not text.strip():
        return mark_safe("")
    key = "md:%d:%s" % (hard_breaks, hashlib.sha256(text.encode("utf-8", "replace")).hexdigest())
    html = cache.get(key)
    if html is None:
        html = _render(text, hard_breaks)
        cache.set(key, html, 3600)
    return mark_safe(html)


_RST_SETTINGS = {
    # Never read files, include raw HTML or run anything: the description comes from an uploaded package.
    "file_insertion_enabled": False,
    "raw_enabled": False,
    "_disable_config": True,
    "report_level": 5,           # don't put warnings / errors into the page
    "halt_level": 5,
    "warning_stream": False,
    "syntax_highlight": "none",
    "doctitle_xform": False,     # keep the first heading in the body
    "initial_header_level": 2,
    "cloak_email_addresses": True,
    "embed_stylesheet": False,
}


def _render_rst(text):
    from docutils.core import publish_parts

    try:
        html = publish_parts(text, writer_name="html5", settings_overrides=dict(_RST_SETTINGS))["body"]
    except Exception:  # broken markup: the caller falls back to plain text
        return None
    return nh3.clean(html, tags=ALLOWED_TAGS, attributes=ALLOWED_ATTRIBUTES, url_schemes=URL_SCHEMES,
                     link_rel="nofollow noopener noreferrer", strip_comments=True)


def render_rst(text):
    """reStructuredText -> sanitised HTML (marked safe), or None if docutils can't parse it. Cached."""
    text = text or ""
    if not text.strip():
        return mark_safe("")
    key = "rst:%s" % hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()
    html = cache.get(key)
    if html is None:
        html = _render_rst(text) or ""
        cache.set(key, html, 3600)
    return mark_safe(html) if html else None


def is_rst(content_type):
    return (content_type or "").split(";")[0].strip().lower() == "text/x-rst"


def is_markdown(content_type):
    """Package descriptions: Markdown unless declared reStructuredText or plain text."""
    ct = (content_type or "").split(";")[0].strip().lower()
    return ct not in ("text/x-rst", "text/plain")
