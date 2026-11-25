import os
from django.core.management.base import BaseCommand
from django.utils import timezone
from job_tickets.models import ChatMessage


class Command(BaseCommand):
    help = "Purge expired ephemeral media files (voice notes, photos, documents) from server storage (7-day WhatsApp transit rule)."

    def handle(self, *args, **options):
        now = timezone.now()
        expired_messages = ChatMessage.objects.filter(
            media_expires_at__lte=now,
            is_purged_from_transit=False
        ).exclude(media_file='')

        count = 0
        total_bytes = 0
        for msg in expired_messages:
            if msg.media_file:
                try:
                    file_path = msg.media_file.path
                    if os.path.exists(file_path):
                        size = os.path.getsize(file_path)
                        os.remove(file_path)
                        total_bytes += size
                except Exception as e:
                    self.stderr.write(f"Error deleting file for message {msg.id}: {e}")
            msg.media_file = None
            msg.is_purged_from_transit = True
            msg.save(update_fields=['media_file', 'is_purged_from_transit'])
            count += 1

        self.stdout.write(self.style.SUCCESS(
            f"Successfully purged {count} ephemeral media files ({total_bytes / (1024*1024):.2f} MB freed)."
        ))
