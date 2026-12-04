# job_tickets/context_processors.py
from django.conf import settings
from django.urls import reverse

from .access_control import get_staff_access, get_staff_landing_route
from .models import CompanyProfile, PlatformSettings
from .workspaces import get_current_workspace

def company_profile(request):
    """Make company profile available in all templates"""
    current_workspace = get_current_workspace(request)
    company = CompanyProfile.get_profile(current_workspace)
    
    # Priority: 1. Company logo, 2. Settings APP_LOGO_URL if valid, 3. Local static logo
    app_logo_url = None
    if company and getattr(company, 'display_logo_url', None):
        app_logo_url = company.display_logo_url
    if not app_logo_url:
        app_logo_url = getattr(settings, 'APP_LOGO_URL', None) or '/static/img/logo.png'

    unread_chat_count = 0
    open_pool_task_count = 0
    my_tasks_count = 0

    user = getattr(request, 'user', None)
    if user and user.is_authenticated:
        try:
            from django.db.models import Q
            from .models import ChatChannel, ChannelMember, Task
            group_channel = ChatChannel.objects.filter(
                workspace=current_workspace,
                channel_type=ChatChannel.CHANNEL_TYPE_GROUP,
                is_private=False
            ).first()
            if group_channel:
                mem = ChannelMember.objects.filter(channel=group_channel, user=user).first()
                last_read_id = mem.last_read_message_id if mem else 0
                unread_chat_count = group_channel.messages.filter(id__gt=last_read_id).exclude(sender=user).count()

            dm_channels = ChatChannel.objects.filter(
                channel_type=ChatChannel.CHANNEL_TYPE_DIRECT,
                members__user=user,
            )
            for dm in dm_channels:
                dm_mem = ChannelMember.objects.filter(channel=dm, user=user).first()
                dm_last_id = dm_mem.last_read_message_id if dm_mem else 0
                unread_chat_count += dm.messages.filter(id__gt=dm_last_id).exclude(sender=user).count()

            task_qs = Task.objects.all()
            if current_workspace:
                task_qs = task_qs.filter(workspace=current_workspace)
            open_pool_task_count = task_qs.filter(
                Q(is_open_to_all=True) | Q(assigned_user__isnull=True, assigned_to__isnull=True),
                status__in=[Task.STATUS_OPEN, Task.STATUS_IN_PROGRESS]
            ).count()
            my_tasks_count = task_qs.filter(
                Q(assigned_user=user) | Q(assigned_to__user=user),
                status__in=[Task.STATUS_OPEN, Task.STATUS_IN_PROGRESS]
            ).count()
        except Exception:
            pass
    
    staff_back_url = ''
    if user and user.is_authenticated and getattr(user, 'is_staff', False):
        back_route = get_staff_landing_route(user, exclude_inventory=True) or 'team_chat_dashboard'
        try:
            staff_back_url = reverse(back_route)
        except Exception:
            staff_back_url = ''

    staff_access = get_staff_access(user)
    whatsapp_system_connected = False
    whatsapp_desk_url = ''
    if user and user.is_authenticated and getattr(user, 'is_staff', False):
        try:
            from .models import WhatsAppIntegrationSettings
            wa_settings = WhatsAppIntegrationSettings.get_settings(current_workspace)
            whatsapp_system_connected = bool(wa_settings and wa_settings.is_enabled)
            if staff_access.get('whatsapp_desk'):
                whatsapp_desk_url = reverse('whatsapp_inbox')
        except Exception:
            pass

    return {
        'app_name': getattr(settings, 'APP_NAME', 'ZynDesk'),
        'platform_company_name': getattr(settings, 'PLATFORM_COMPANY_NAME', 'CoreZyn'),
        'app_logo_url': app_logo_url,
        'current_workspace': current_workspace,
        'company': company,
        'platform': PlatformSettings.get_settings(),
        'staff_access': staff_access,
        'staff_back_url': staff_back_url,
        'whatsapp_system_connected': whatsapp_system_connected,
        'whatsapp_desk_url': whatsapp_desk_url,
        'unread_chat_count': unread_chat_count,
        'open_pool_task_count': open_pool_task_count,
        'my_tasks_count': my_tasks_count,
        'release_info': {
            'web_version': getattr(settings, 'WEB_RELEASE_VERSION', 'dev'),
            'poll_interval_ms': max(getattr(settings, 'WEB_RELEASE_POLL_INTERVAL_SECONDS', 300), 60) * 1000,
        },
    }
