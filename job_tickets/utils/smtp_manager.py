import secrets
import socket
import ssl
import smtplib
from django.core.mail import EmailMessage
from django.core.mail.backends.smtp import EmailBackend
from django.utils import timezone


from datetime import timedelta
import logging
from django.db import transaction
from django.db.models import Q

CONNECTION_FIELDS = ('host', 'port', 'username', 'password', 'from_email', 'use_tls', 'use_ssl')


def snapshot(config):
    return {key: getattr(config, key) for key in (*CONNECTION_FIELDS, 'updated_at')}


def event(config, action, actor=None):
    config.connection_events.create(action=action, actor=actor.username if actor else 'System',
                                    server=f'{config.host}:{config.port}')


def record_health(config, ok, action, *, always=False, actor=None):
    if not config.pk or not config.host or (not always and config.is_verified == ok and config.last_tested_at):
        return
    try:
        with transaction.atomic():
            rows = type(config).objects.filter(pk=config.pk, **snapshot(config))
            if not always:
                rows = rows.exclude(is_verified=ok, last_tested_at__isnull=False)
            if rows.update(is_verified=ok, last_tested_at=timezone.now()):
                event(config, action, actor)
    except Exception:
        # A logging failure must never cause a delivered email to be retried.
        logging.getLogger(__name__).warning('Could not update SMTP status for %s', config.pk)


class MonitoredBackend(EmailBackend):
    def send_messages(self, email_messages):
        try:
            count = super().send_messages(email_messages)
        except smtplib.SMTPRecipientsRefused:
            # A rejected address does not mean the server is offline.
            raise
        except (OSError, smtplib.SMTPException):
            record_health(self.config, False, 'Delivery failed')
            raise
        if email_messages:
            record_health(self.config, bool(count), 'Delivery succeeded' if count else 'Delivery failed')
        return count


def check_due_connections():
    from ..models import SMTPSettings
    now = timezone.now()
    due = SMTPSettings.objects.exclude(host='').filter(
        Q(last_tested_at__isnull=True) | Q(last_tested_at__lte=now-timedelta(minutes=30)))
    for config in due:
        if not due.filter(pk=config.pk, **snapshot(config)).update(last_tested_at=now):
            continue
        try:
            with get_smtp_backend(config, monitor=False) as backend:
                ok = backend.connection.noop()[0] == 250
        except (OSError, smtplib.SMTPException, ValueError):
            ok = False
        record_health(config, ok, 'Connection check passed' if ok else 'Connection check failed', always=True)


def get_smtp_backend(smtp_settings, *, monitor=True):
    """Creates a dynamic Django SMTP email backend from model settings with smart TLS/SSL auto-guard."""
    host = (smtp_settings.host or '').strip()
    if not host:
        raise ValueError('SMTP host is required.')
    try:
        port = int(smtp_settings.port)
    except (ValueError, TypeError):
        raise ValueError("Invalid SMTP port.")

    if not 1 <= port <= 65535:
        raise ValueError('Invalid SMTP port.')
    use_tls = bool(smtp_settings.use_tls)
    use_ssl = bool(smtp_settings.use_ssl)

    # Auto-adjust SSL/TLS based on standard ports if misconfigured or both are False
    if port == 465 and not use_ssl:
        use_ssl = True
        use_tls = False
    elif port == 587 and not use_tls and not use_ssl:
        use_tls = True
        use_ssl = False
    elif use_tls and use_ssl:
        # Django EmailBackend forbids both being True
        if port == 465:
            use_tls = False
            use_ssl = True
        else:
            use_ssl = False
            use_tls = True

    if smtp_settings.password and not (use_ssl or use_tls):
        raise ValueError('Enable TLS or SSL for authenticated SMTP.')
    if smtp_settings.password and not (smtp_settings.username or '').strip():
        raise ValueError('Enter the SMTP username.')
    backend = (MonitoredBackend if monitor else EmailBackend)(
        host=host,
        port=port,
        username=smtp_settings.username.strip() if smtp_settings.username else "",
        password=smtp_settings.password or "",
        use_tls=use_tls,
        use_ssl=use_ssl,
        timeout=10,
        fail_silently=False,
    )
    backend.config = smtp_settings
    return backend


def test_smtp_connection(smtp_settings, recipient_email, *, persist=True):
    """
    Sends a live test verification email to confirm socket handshake,
    credentials authentication, and outbound delivery.
    """
    try:
        backend = get_smtp_backend(smtp_settings, monitor=False)
        from_addr = (
            (smtp_settings.from_email or '').strip()
            or (smtp_settings.username or '').strip()
            or 'noreply@yourdomain.com'
        )

        test_id = secrets.token_hex(3).upper()
        subject = f"ZynDesk email test {test_id}"
        body = (
            f"Hello,\n\n"
            f"This is an automated test email confirming that your SMTP server connection on ZynDesk is active, "
            f"verified, and ready for outbound system communications.\n\n"
            f"Host: {smtp_settings.host}:{smtp_settings.port}\n"
            f"Protocol: {'SSL' if smtp_settings.use_ssl or smtp_settings.port == 465 else ('TLS' if smtp_settings.use_tls or smtp_settings.port == 587 else 'Standard')}\n"
            f"Tested At: {timezone.now().strftime('%Y-%m-%d %H:%M:%S UTC')}\n\n"
            f"Security verification OTPs, automated daily business summaries, and service alerts can now be delivered through this channel.\n\n"
            f"— CoreZyn ZynDesk Notification Engine"
        )

        message = EmailMessage(
            subject=subject,
            body=body,
            from_email=from_addr,
            to=[recipient_email],
            connection=backend,
        )
        if message.send(fail_silently=False) != 1:
            raise smtplib.SMTPException('The server did not accept the test email.')

        smtp_settings.is_verified = True
        smtp_settings.last_tested_at = timezone.now()
        if persist:
            smtp_settings.save(update_fields=['is_verified', 'last_tested_at'])
        return True, f"Mail server accepted test {test_id} for {recipient_email}. Check your inbox or spam folder."
    except smtplib.SMTPAuthenticationError as e:
        smtp_settings.is_verified = False
        if persist:
            smtp_settings.save(update_fields=['is_verified'])
        err_msg = e.smtp_error.decode('utf-8', errors='ignore') if isinstance(e.smtp_error, bytes) else str(e.smtp_error)
        return False, f"Authentication Failed (535): Invalid username or password for '{smtp_settings.username}'. Please check your mailbox password in your mail provider (Hostinger/Gmail) and try again. ({err_msg})"
    except (socket.timeout, TimeoutError):
        smtp_settings.is_verified = False
        if persist:
            smtp_settings.save(update_fields=['is_verified'])
        return False, f"Connection Timed Out: Could not reach {smtp_settings.host}:{smtp_settings.port} within 10 seconds. Check if host/port or SSL/TLS settings are correct."
    except smtplib.SMTPServerDisconnected as e:
        smtp_settings.is_verified = False
        if persist:
            smtp_settings.save(update_fields=['is_verified'])
        return False, f"Server Disconnected: {smtp_settings.host} closed the connection unexpectedly. Ensure Port {smtp_settings.port} matches your SSL/TLS settings. ({str(e)})"
    except ssl.SSLError as e:
        smtp_settings.is_verified = False
        if persist:
            smtp_settings.save(update_fields=['is_verified'])
        return False, f"SSL/TLS Security Error: {str(e)}. Please check whether Port {smtp_settings.port} expects SSL (465) or TLS (587)."
    except socket.gaierror:
        smtp_settings.is_verified = False
        if persist:
            smtp_settings.save(update_fields=['is_verified'])
        return False, f"DNS Lookup Failed: Host '{smtp_settings.host}' could not be resolved. Please verify the SMTP host server name."
    except smtplib.SMTPSenderRefused:
        if persist:
            smtp_settings.is_verified = False
            smtp_settings.save(update_fields=['is_verified'])
        return False, "Sender rejected. Use your SMTP account email or a sender approved by your provider."
    except smtplib.SMTPException as e:
        smtp_settings.is_verified = False
        if persist:
            smtp_settings.save(update_fields=['is_verified'])
        return False, f"SMTP Error: {str(e)}"
    except Exception as e:
        smtp_settings.is_verified = False
        if persist:
            smtp_settings.save(update_fields=['is_verified'])
        return False, f"SMTP Connection Failed: {str(e)}"


def send_security_otp_email(smtp_settings, recipient_email, otp_code, action_label="Factory Reset"):
    """
    Delivers a cryptographically generated 6-digit security OTP.
    Strictly fails if SMTP is not verified or delivery encounters an error.
    """
    if not smtp_settings.is_verified:
        raise ValueError("SMTP email is not verified. An active, tested SMTP configuration is mandatory.")

    backend = get_smtp_backend(smtp_settings)
    from_addr = smtp_settings.from_email.strip() or smtp_settings.username.strip() or 'noreply@yourdomain.com'

    subject = f"CRITICAL: ZynDesk Security OTP for {action_label}"
    body = (
        f"IMPORTANT SECURITY NOTICE\n"
        f"=========================\n\n"
        f"A critical administrative operation has been requested on ZynDesk:\n"
        f"Operation: {action_label}\n"
        f"Timestamp: {timezone.now().strftime('%Y-%m-%d %H:%M:%S UTC')}\n\n"
        f"Your 6-Digit One-Time Security Code is:\n\n"
        f"    >>  {otp_code}  <<\n\n"
        f"This code will expire in 10 minutes.\n"
        f"It is strictly required to authorize the requested operation.\n\n"
        f"If you did NOT request this, someone may have accessed your unlocked session. "
        f"Please change your password immediately.\n\n"
        f"— CoreZyn ZynDesk Security System"
    )

    message = EmailMessage(
        subject=subject,
        body=body,
        from_email=from_addr,
        to=[recipient_email],
        connection=backend,
    )
    if message.send(fail_silently=False) != 1:
        raise smtplib.SMTPException('The server did not accept the verification email.')
