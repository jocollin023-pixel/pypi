from django import template
from django.templatetags.static import static
from django.utils.html import format_html

register = template.Library()


@register.simple_tag
def avatar(user, size=""):
    """A user's profile picture, or the default person picture. size: "", "small", "medium" or "big"."""
    classes = f"avatar {size}".strip()
    url = getattr(user, "avatar_url", "") if user is not None else ""
    if not url:
        url = static("img/avatar-default.svg")
    return format_html('<img class="{}" src="{}" alt="" loading="lazy">', classes, url)
