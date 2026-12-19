# job_tickets/routing.py (UPDATED)

from django.urls import re_path
from . import consumers

# A list of all WebSocket URL patterns your app supports
websocket_urlpatterns = [
    re_path(r'^ws/chat/(?P<channel_id>\d+)/$', consumers.ConversationConsumer.as_asgi()),
    # 1. Job-specific status for client/detail pages
    re_path(r'ws/job_status/(?P<job_code>\w+)/$', consumers.JobStatusConsumer.as_asgi()),
    
    # 2. General updates for Staff Dashboard
    re_path(r'ws/staff_updates/$', consumers.StaffDashboardConsumer.as_asgi()),

    # 3. General updates for Technician Dashboard
    re_path(r'ws/technician_updates/$', consumers.TechnicianDashboardConsumer.as_asgi()),

    # 4. Live Task Chat Room & Status
    re_path(r'ws/tasks/(?P<task_id>\d+)/$', consumers.TaskChatConsumer.as_asgi()),

    # 5. Live Task Feed for Staff Dashboard
    re_path(r'ws/staff_tasks/$', consumers.StaffTaskDashboardConsumer.as_asgi()),

    # 6. Live Task Feed for Technician Dashboard
    re_path(r'ws/tech_tasks/$', consumers.TechnicianTaskDashboardConsumer.as_asgi()),

    # 7. Fallback: Cleanly reject unrecognized WebSocket routes (e.g. Next.js HMR or bot probes)
    re_path(r'^.*$', consumers.FallbackRejectConsumer.as_asgi()),
]
