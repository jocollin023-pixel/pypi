from django import template
from django.utils.html import format_html

from core.markdown import is_markdown, is_rst, render_markdown, render_rst

register = template.Library()


@register.filter
def markdown(text):
    """Render Markdown (forum posts use hard line breaks, so a single Enter starts a new line)."""
    return render_markdown(text, hard_breaks=True)


@register.filter
def readme(text, content_type=""):
    """Render a package description: Markdown, reStructuredText, or plain text kept as written."""
    if is_markdown(content_type):
        return format_html('<div class="markdown">{}</div>', render_markdown(text))
    if is_rst(content_type):
        html = render_rst(text)
        if html is not None:
            return format_html('<div class="markdown rst">{}</div>', html)
    return format_html('<pre class="readme-plain">{}</pre>', text)
