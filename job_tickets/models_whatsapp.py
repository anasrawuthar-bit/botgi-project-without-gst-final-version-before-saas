from django.contrib.auth import get_user_model
from django.db import models
from django.utils import timezone

User = get_user_model()


class WhatsAppDeskThread(models.Model):
    """Local conversation thread for WhatsApp Cloud API & WhatsApp Desk."""

    workspace = models.ForeignKey(
        'job_tickets.CompanyWorkspace',
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='whatsapp_desk_threads',
    )
    wa_id = models.CharField(max_length=64, db_index=True)
    phone = models.CharField(max_length=32, db_index=True)
    display_name = models.CharField(max_length=150, blank=True, default='')
    unread_count = models.PositiveIntegerField(default=0)
    last_customer_message_at = models.DateTimeField(null=True, blank=True)
    window_expires_at = models.DateTimeField(null=True, blank=True)
    is_meta_ad_window = models.BooleanField(default=False)
    last_message_preview = models.CharField(max_length=255, blank=True, default='')
    last_message_from_me = models.BooleanField(default=False)
    last_message_ack = models.PositiveSmallIntegerField(default=0)
    last_message_at = models.DateTimeField(null=True, blank=True, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-last_message_at', '-updated_at']
        unique_together = [('workspace', 'wa_id')]

    def __str__(self):
        return f"{self.display_name or self.phone} ({self.wa_id})"

    @property
    def is_window_open(self) -> bool:
        if not self.window_expires_at:
            return False
        return timezone.now() < self.window_expires_at


class WhatsAppDeskMessage(models.Model):
    """Individual inbound or outbound WhatsApp message stored for WhatsApp Desk."""

    TYPE_TEXT = 'text'
    TYPE_IMAGE = 'image'
    TYPE_DOCUMENT = 'document'
    TYPE_AUDIO = 'audio'
    TYPE_VIDEO = 'video'
    TYPE_TEMPLATE = 'template'
    TYPE_INTERACTIVE = 'interactive'
    TYPE_LOCATION = 'location'
    TYPE_UNSUPPORTED = 'unsupported'

    ACK_PENDING = 0
    ACK_SENT = 1
    ACK_DELIVERED = 2
    ACK_READ = 3
    ACK_FAILED = 4

    thread = models.ForeignKey(
        WhatsAppDeskThread,
        on_delete=models.CASCADE,
        related_name='messages',
    )
    external_message_id = models.CharField(max_length=128, blank=True, default='', db_index=True)
    from_me = models.BooleanField(default=False)
    sender_user = models.ForeignKey(
        User,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='whatsapp_desk_messages',
    )
    message_type = models.CharField(max_length=24, default=TYPE_TEXT)
    body = models.TextField(blank=True, default='')
    media_file = models.FileField(upload_to='whatsapp_desk/%Y/%m/', null=True, blank=True)
    media_mime_type = models.CharField(max_length=100, blank=True, default='')
    media_filename = models.CharField(max_length=255, blank=True, default='')
    reply_to_message_id = models.CharField(max_length=128, blank=True, default='')
    reply_to_preview = models.CharField(max_length=255, blank=True, default='')
    ack = models.PositiveSmallIntegerField(default=ACK_SENT)
    error_message = models.TextField(blank=True, default='')
    raw_payload = models.JSONField(default=dict, blank=True)
    timestamp = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        ordering = ['timestamp', 'id']

    def __str__(self):
        direction = 'OUT' if self.from_me else 'IN'
        return f"[{direction}:{self.message_type}] {self.thread.phone}"


class WhatsAppPendingLead(models.Model):
    """
    Staging queue for incoming Meta Click-to-WhatsApp Ad & new WhatsApp enquiries
    awaiting staff confirmation (Accept/Claim, Revoke, or Dismiss) before becoming SalesLead.
    """

    SOURCE_META_AD = 'meta_ad'
    SOURCE_WHATSAPP = 'whatsapp'
    SOURCE_CHOICES = [
        (SOURCE_META_AD, 'Meta Ad (Click-to-WhatsApp)'),
        (SOURCE_WHATSAPP, 'Direct WhatsApp'),
    ]

    STATUS_PENDING = 'pending'
    STATUS_ACCEPTED = 'accepted'
    STATUS_REVOKED = 'revoked'
    STATUS_DISMISSED = 'dismissed'
    STATUS_CHOICES = [
        (STATUS_PENDING, 'Pending Confirmation'),
        (STATUS_ACCEPTED, 'Accepted'),
        (STATUS_REVOKED, 'Revoked to Pending'),
        (STATUS_DISMISSED, 'Dismissed'),
    ]

    workspace = models.ForeignKey(
        'job_tickets.CompanyWorkspace',
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='whatsapp_pending_leads',
    )
    thread = models.ForeignKey(
        WhatsAppDeskThread,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='pending_leads',
    )
    phone = models.CharField(max_length=32, db_index=True)
    customer_name = models.CharField(max_length=150, blank=True, default='')
    source = models.CharField(max_length=24, choices=SOURCE_CHOICES, default=SOURCE_WHATSAPP, db_index=True)
    ad_id = models.CharField(max_length=64, blank=True, default='')
    ad_headline = models.CharField(max_length=255, blank=True, default='')
    ad_body = models.TextField(blank=True, default='')
    ad_source_url = models.URLField(max_length=500, blank=True, default='')
    ctwa_clid = models.CharField(max_length=255, blank=True, default='')
    initial_message = models.TextField(blank=True, default='')
    messages_count = models.PositiveIntegerField(default=1)
    status = models.CharField(max_length=24, choices=STATUS_CHOICES, default=STATUS_PENDING, db_index=True)
    claimed_by = models.ForeignKey(
        User,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='claimed_wa_leads',
    )
    accepted_at = models.DateTimeField(null=True, blank=True)
    sales_lead = models.ForeignKey(
        'job_tickets.SalesLead',
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='whatsapp_pending_records',
    )
    reviewed_by = models.ForeignKey(
        User,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='reviewed_wa_leads',
    )
    dismiss_reason = models.CharField(max_length=255, blank=True, default='')
    last_message_at = models.DateTimeField(default=timezone.now, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-last_message_at', '-created_at']

    def __str__(self):
        return f"{self.customer_name or self.phone} [{self.get_source_display()}] ({self.status})"
