from django.utils.translation import gettext as _

from .models import RepositoryMember


def member_role(user, repository):
    if not user or not getattr(user, "is_authenticated", False):
        return None
    m = RepositoryMember.objects.filter(repository=repository, user=user).first()
    return m.role if m else None


def can_read_repository(identity, repository):
    """identity: tokens.auth.Identity"""
    if identity.token is not None and not identity.token.allows_repository(repository):
        return False
    if not repository.is_private:
        return True
    user = identity.user
    if user is None:
        return False
    if user.is_staff:
        return True
    if identity.token is not None and identity.token.repository_id == repository.pk:
        return True
    return member_role(user, repository) is not None


def account_denial(identity, repository):
    """The part of publish_denial that does not depend on the package: who is publishing, with which key,
    into which repository. Returns a reason string, or None."""
    user = identity.user
    if user is None:
        return _("Authentication required: use an API key with the 'publish' scope.")
    if not user.can_act:
        return _("Account is suspended or inactive.")
    if getattr(user, "upload_blocked", False):
        return _("Uploads have been disabled for your account by an administrator.")
    if identity.token is not None:
        if not identity.token.can_publish:
            return _("This API key only has the 'read' scope.")
        if not identity.token.allows_repository(repository):
            return _("This API key is restricted to another repository.")
    if not repository.allow_uploads:
        return _("Uploads to repository '%(repo)s' are disabled.") % {"repo": repository.slug}
    return None


def publish_denial(identity, repository, package=None):
    """Return a reason string if `identity` may NOT publish, else None."""
    denial = account_denial(identity, repository)
    if denial:
        return denial
    user = identity.user
    if user.is_staff:
        return None
    role = member_role(user, repository)
    if package is not None:
        if package.is_maintainer(user) or role == RepositoryMember.ROLE_ADMIN:
            return None
        return _("You are not a maintainer of '%(name)s'.") % {"name": package.name}
    if repository.open_publishing or role in (RepositoryMember.ROLE_WRITE, RepositoryMember.ROLE_ADMIN):
        return None
    return _("You do not have publish rights on repository '%(repo)s'.") % {"repo": repository.slug}


def can_manage_package(user, package):
    if not user or not user.is_authenticated or not user.can_act:
        return False
    if user.is_staff:
        return True
    if package.is_owner(user):
        return True
    return member_role(user, package.repository) == RepositoryMember.ROLE_ADMIN
