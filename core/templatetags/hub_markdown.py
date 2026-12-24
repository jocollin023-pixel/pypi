from django import template
from django.utils.html import format_html

from core.markdown import is_markdown, render_markdown

register = template.Library()


@register.filter
def markdown(text):
    """Render Markdown (forum posts use hard line breaks, so a single Enter starts a new line)."""
    return render_markdown(text, hard_breaks=True)


@register.filter
def readme(text, content_type=""):
    """Render a package description: Markdown, or preformatted text for reStructuredText / plain text."""
    if is_markdown(content_type):
        return format_html('<div class="markdown">{}</div>', render_markdown(text))
    return format_html('<pre class="readme-plain">{}</pre>', text)
