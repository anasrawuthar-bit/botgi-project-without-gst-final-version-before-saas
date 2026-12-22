from django.contrib.auth.models import User

from .models import CompanyUserMembership, CompanyWorkspace
from django.db.models import Q


def collaboration_workspace(user, selected=None):
    """Use an active membership, or the profile of a legacy technician."""
    if user.is_superuser:
        return selected or CompanyWorkspace.objects.filter(owner=user).first()
    memberships = user.workspace_memberships.all()
    if memberships.exists():
        active = memberships.filter(is_active=True).select_related('workspace')
        if selected and active.filter(workspace=selected).exists():
            return selected
        member = active.order_by('workspace_id').first()
        if not member:
            from django.core.exceptions import PermissionDenied
            raise PermissionDenied
        return member.workspace
    return getattr(getattr(user, 'technician_profile', None), 'workspace', None)


def collaboration_users(workspace):
    users = User.objects.filter(is_active=True)
    if workspace is None:
        return users.filter(workspace_memberships__isnull=True, technician_profile__workspace__isnull=True)
    return users.filter(
        Q(workspace_memberships__workspace=workspace, workspace_memberships__is_active=True)
        | Q(workspace_memberships__isnull=True, technician_profile__workspace=workspace)
        | Q(pk=workspace.owner_id)
    ).distinct()


def get_user_workspace_queryset(user):
    if not user or not getattr(user, 'is_authenticated', False):
        return CompanyWorkspace.objects.none()

    if getattr(user, 'is_superuser', False):
        return CompanyWorkspace.objects.all().order_by('name')

    return (
        CompanyWorkspace.objects.filter(memberships__user=user, memberships__is_active=True)
        .distinct()
        .order_by('name')
    )


def get_current_workspace(request):
    if getattr(request, 'current_workspace', None) is not None:
        return request.current_workspace

    workspace = get_user_workspace_queryset(getattr(request, 'user', None)).first()
    request.current_workspace = workspace
    return workspace


def ensure_user_workspace_membership(user, workspace, role=CompanyUserMembership.ROLE_STAFF):
    if not isinstance(user, User) or not workspace:
        return None
    membership, _ = CompanyUserMembership.objects.get_or_create(
        workspace=workspace,
        user=user,
        defaults={'role': role},
    )
    return membership
