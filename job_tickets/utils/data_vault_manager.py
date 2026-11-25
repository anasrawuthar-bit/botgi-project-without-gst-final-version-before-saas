import base64
import gzip
import json
import secrets
from datetime import timedelta

from django.core import serializers
from django.db import transaction
from django.db.models import Max
from django.utils import timezone

from ..models import (
    AccountTransaction,
    Assignment,
    Client,
    DailyJobCodeSequence,
    DataWipeRecoveryVault,
    Expense,
    FinancialAccount,
    InventoryBill,
    InventoryEntry,
    JobReminder,
    JobTicket,
    JobTicketLog,
    JobTicketPhoto,
    ProductSale,
    ServiceLog,
    SpecializedService,
    Task,
    TaskAttachment,
    TaskMessage,
    WhatsAppNotificationLog,
)
from ..models_crm import (
    LeadActivityLog,
    LeadStickyNote,
    SalesLead,
)


def create_vault_snapshot(user, workspace=None):
    """
    Serializes all operational data (tickets, customers, CRM leads, billing,
    expenses, inventory, logs) into a compressed 30-day recovery vault snapshot.
    """
    def _scope(qs):
        if workspace and hasattr(qs.model, 'workspace'):
            return qs.filter(workspace=workspace)
        return qs.all()

    # Gather querysets
    jobs_qs = _scope(JobTicket.objects)
    job_ids = list(jobs_qs.values_list('id', flat=True))

    clients_qs = _scope(Client.objects)
    service_logs_qs = ServiceLog.objects.filter(job_ticket_id__in=job_ids)
    photos_qs = JobTicketPhoto.objects.filter(job_ticket_id__in=job_ids)
    ticket_logs_qs = JobTicketLog.objects.filter(job_ticket_id__in=job_ids)
    specialized_services_qs = SpecializedService.objects.filter(job_ticket_id__in=job_ids)
    assignments_qs = Assignment.objects.filter(job_id__in=job_ids)
    reminders_qs = JobReminder.objects.filter(job_ticket_id__in=job_ids)

    expenses_qs = _scope(Expense.objects)
    sales_qs = _scope(ProductSale.objects)
    inventory_entries_qs = _scope(InventoryEntry.objects)
    inventory_bills_qs = _scope(InventoryBill.objects)

    leads_qs = _scope(SalesLead.objects)
    lead_ids = list(leads_qs.values_list('id', flat=True))
    lead_notes_qs = LeadStickyNote.objects.filter(lead_id__in=lead_ids)
    lead_logs_qs = LeadActivityLog.objects.filter(lead_id__in=lead_ids)

    tasks_qs = _scope(Task.objects)
    task_ids = list(tasks_qs.values_list('id', flat=True))
    task_msgs_qs = TaskMessage.objects.filter(task_id__in=task_ids)
    task_attachments_qs = TaskAttachment.objects.filter(task_id__in=task_ids)

    # Serialize all querysets
    all_objects = []
    for qs in [
        clients_qs,
        jobs_qs,
        service_logs_qs,
        photos_qs,
        ticket_logs_qs,
        specialized_services_qs,
        assignments_qs,
        reminders_qs,
        expenses_qs,
        sales_qs,
        inventory_entries_qs,
        inventory_bills_qs,
        leads_qs,
        lead_notes_qs,
        lead_logs_qs,
        tasks_qs,
        task_msgs_qs,
        task_attachments_qs,
    ]:
        serialized_data = serializers.serialize('json', qs)
        all_objects.extend(json.loads(serialized_data))

    # Compress to Gzipped Base64
    raw_json = json.dumps(all_objects, ensure_ascii=False)
    compressed = gzip.compress(raw_json.encode('utf-8'))
    b64_payload = base64.b64encode(compressed).decode('ascii')

    summary_meta = {
        'total_records': len(all_objects),
        'jobs_count': len(job_ids),
        'clients_count': clients_qs.count(),
        'expenses_count': expenses_qs.count(),
        'leads_count': len(lead_ids),
        'tasks_count': len(task_ids),
        'created_at_iso': timezone.now().isoformat(),
        'created_by_username': user.username,
    }

    vault_id = f"VAULT-{timezone.now().strftime('%Y%m%d%H%M')}-{secrets.token_hex(3).upper()}"
    expires_at = timezone.now() + timedelta(days=30)

    vault = DataWipeRecoveryVault.objects.create(
        vault_id=vault_id,
        workspace=workspace,
        created_by=user,
        expires_at=expires_at,
        status=DataWipeRecoveryVault.STATUS_ACTIVE,
        summary_meta=summary_meta,
        payload_json=b64_payload,
    )
    return vault


def execute_factory_reset(user, workspace=None):
    """
    Safely executes a full operational factory reset:
    1. Creates a 30-Day Recovery Vault snapshot.
    2. Atomically wipes operational tables (tickets, customers, CRM, expenses, etc.)
    3. Keeps users, profiles, SMTP settings, and workspace structures intact.
    """
    with transaction.atomic():
        # Step 1: Create restorable 30-day vault snapshot
        vault = create_vault_snapshot(user, workspace=workspace)

        def _scope(qs):
            if workspace and hasattr(qs.model, 'workspace'):
                return qs.filter(workspace=workspace)
            return qs.all()

        jobs_qs = _scope(JobTicket.objects)
        job_ids = list(jobs_qs.values_list('id', flat=True))

        leads_qs = _scope(SalesLead.objects)
        lead_ids = list(leads_qs.values_list('id', flat=True))

        tasks_qs = _scope(Task.objects)
        task_ids = list(tasks_qs.values_list('id', flat=True))

        # Reverse dependency deletion
        JobTicketPhoto.objects.filter(job_ticket_id__in=job_ids).delete()
        ServiceLog.objects.filter(job_ticket_id__in=job_ids).delete()
        JobTicketLog.objects.filter(job_ticket_id__in=job_ids).delete()
        SpecializedService.objects.filter(job_ticket_id__in=job_ids).delete()
        Assignment.objects.filter(job_id__in=job_ids).delete()
        JobReminder.objects.filter(job_ticket_id__in=job_ids).delete()
        WhatsAppNotificationLog.objects.filter(job_ticket_id__in=job_ids).delete()
        AccountTransaction.objects.filter(job_ticket_id__in=job_ids).delete()

        LeadStickyNote.objects.filter(lead_id__in=lead_ids).delete()
        LeadActivityLog.objects.filter(lead_id__in=lead_ids).delete()
        leads_qs.delete()

        TaskMessage.objects.filter(task_id__in=task_ids).delete()
        TaskAttachment.objects.filter(task_id__in=task_ids).delete()
        tasks_qs.delete()

        _scope(Expense.objects).delete()
        _scope(ProductSale.objects).delete()
        _scope(InventoryEntry.objects).delete()
        _scope(InventoryBill.objects).delete()

        jobs_qs.delete()
        _scope(Client.objects).delete()

        return {
            'ok': True,
            'vault_id': vault.vault_id,
            'summary': vault.summary_meta,
            'expires_at': vault.expires_at.strftime('%Y-%m-%d %H:%M'),
        }


def restore_vault_snapshot(vault, user, workspace=None):
    """
    Restores an active 30-day recovery vault snapshot with Smart Non-Destructive
    Conflict Resolution for job numbers.
    """
    if vault.is_expired or vault.status != DataWipeRecoveryVault.STATUS_ACTIVE:
        raise ValueError("This recovery vault has expired or is no longer active.")

    with transaction.atomic():
        # Decompress payload
        compressed = base64.b64decode(vault.payload_json.encode('ascii'))
        raw_json = gzip.decompress(compressed).decode('utf-8')
        items = json.loads(raw_json)

        # Categorize items by model
        grouped = {}
        for item in items:
            model_name = item.get('model')
            grouped.setdefault(model_name, []).append(item)

        client_id_map = {}
        job_id_map = {}
        lead_id_map = {}
        task_id_map = {}
        conflicts_resolved = 0
        restored_jobs_count = 0

        # 1. Restore Clients
        for item in grouped.get('job_tickets.client', []):
            old_pk = item['pk']
            fields = item['fields']
            phone = fields.get('phone')
            existing_client = None
            if phone:
                existing_client = Client.objects.filter(phone=phone).first()

            if existing_client:
                client_id_map[old_pk] = existing_client.id
            else:
                new_client = Client.objects.create(**fields)
                client_id_map[old_pk] = new_client.id

        # 2. Restore Job Tickets with Smart Non-Destructive Conflict Resolution
        existing_job_codes = set(JobTicket.objects.values_list('job_code', flat=True))

        for item in grouped.get('job_tickets.jobticket', []):
            old_pk = item['pk']
            fields = dict(item['fields'])

            orig_code = fields.get('job_code', '')
            final_code = orig_code
            was_conflicted = False

            if orig_code in existing_job_codes:
                # Collision detected with a newly created post-wipe job!
                # Generate a clean conflict suffix without touching the new active job
                conflicts_resolved += 1
                was_conflicted = True
                suffix_counter = 1
                candidate = f"{orig_code}-R"
                while candidate in existing_job_codes:
                    suffix_counter += 1
                    candidate = f"{orig_code}-R{suffix_counter}"
                final_code = candidate

            fields['job_code'] = final_code
            existing_job_codes.add(final_code)

            if was_conflicted:
                note_banner = f"\n[Restored from 30-Day Backup {vault.vault_id}. Original Job Code: {orig_code}]"
                fields['reported_issue'] = (fields.get('reported_issue') or '') + note_banner

            # Re-map foreign keys if needed
            if 'client' in fields and fields['client'] in client_id_map:
                fields['client_id'] = client_id_map[fields.pop('client')]
            elif 'client' in fields:
                fields.pop('client')

            new_job = JobTicket.objects.create(**fields)
            job_id_map[old_pk] = new_job.id
            restored_jobs_count += 1

        # 3. Restore Job Related Records
        for item in grouped.get('job_tickets.servicelog', []):
            fields = dict(item['fields'])
            old_job_fk = fields.get('job_ticket')
            if old_job_fk in job_id_map:
                fields['job_ticket_id'] = job_id_map[old_job_fk]
                fields.pop('job_ticket', None)
                ServiceLog.objects.create(**fields)

        for item in grouped.get('job_tickets.jobticketlog', []):
            fields = dict(item['fields'])
            old_job_fk = fields.get('job_ticket')
            if old_job_fk in job_id_map:
                fields['job_ticket_id'] = job_id_map[old_job_fk]
                fields.pop('job_ticket', None)
                JobTicketLog.objects.create(**fields)

        for item in grouped.get('job_tickets.jobticketphoto', []):
            fields = dict(item['fields'])
            old_job_fk = fields.get('job_ticket')
            if old_job_fk in job_id_map:
                fields['job_ticket_id'] = job_id_map[old_job_fk]
                fields.pop('job_ticket', None)
                JobTicketPhoto.objects.create(**fields)

        for item in grouped.get('job_tickets.specializedservice', []):
            fields = dict(item['fields'])
            old_job_fk = fields.get('job_ticket')
            if old_job_fk in job_id_map:
                fields['job_ticket_id'] = job_id_map[old_job_fk]
                fields.pop('job_ticket', None)
                SpecializedService.objects.create(**fields)

        # 4. Restore Expenses, Sales, Inventory
        for item in grouped.get('job_tickets.expense', []):
            fields = dict(item['fields'])
            if 'job_ticket' in fields and fields['job_ticket'] in job_id_map:
                fields['job_ticket_id'] = job_id_map[fields.pop('job_ticket')]
            elif 'job_ticket' in fields:
                fields.pop('job_ticket')
            Expense.objects.create(**fields)

        for item in grouped.get('job_tickets.productsale', []):
            fields = dict(item['fields'])
            if 'job_ticket' in fields and fields['job_ticket'] in job_id_map:
                fields['job_ticket_id'] = job_id_map[fields.pop('job_ticket')]
            elif 'job_ticket' in fields:
                fields.pop('job_ticket')
            ProductSale.objects.create(**fields)

        for item in grouped.get('job_tickets.inventoryentry', []):
            fields = dict(item['fields'])
            if 'job_ticket' in fields and fields['job_ticket'] in job_id_map:
                fields['job_ticket_id'] = job_id_map[fields.pop('job_ticket')]
            elif 'job_ticket' in fields:
                fields.pop('job_ticket')
            InventoryEntry.objects.create(**fields)

        # 5. Restore CRM Leads
        for item in grouped.get('job_tickets.saleslead', []):
            old_pk = item['pk']
            fields = dict(item['fields'])
            new_lead = SalesLead.objects.create(**fields)
            lead_id_map[old_pk] = new_lead.id

        for item in grouped.get('job_tickets.leadstickynote', []):
            fields = dict(item['fields'])
            old_lead_fk = fields.get('lead')
            if old_lead_fk in lead_id_map:
                fields['lead_id'] = lead_id_map[old_lead_fk]
                fields.pop('lead', None)
                LeadStickyNote.objects.create(**fields)

        # 6. Restore Tasks
        for item in grouped.get('job_tickets.task', []):
            old_pk = item['pk']
            fields = dict(item['fields'])
            if 'job_reference' in fields and fields['job_reference'] in job_id_map:
                fields['job_reference_id'] = job_id_map[fields.pop('job_reference')]
            elif 'job_reference' in fields:
                fields.pop('job_reference')
            new_task = Task.objects.create(**fields)
            task_id_map[old_pk] = new_task.id

        # 7. Sync Daily Sequence Counter
        today = timezone.localdate()
        today_prefix = today.strftime('%y%m%d')
        today_jobs = JobTicket.objects.filter(job_code__contains=f"-{today_prefix}-")
        max_num = 0
        for tj in today_jobs:
            parts = tj.job_code.split('-')
            if len(parts) >= 3:
                num_part = parts[2].split('-')[0]
                try:
                    num_val = int(num_part)
                    if num_val > max_num:
                        max_num = num_val
                except ValueError:
                    pass

        if max_num > 0:
            seq, _ = DailyJobCodeSequence.objects.get_or_create(date=today)
            if max_num > seq.last_counter:
                seq.last_counter = max_num
                seq.save(update_fields=['last_counter'])

        # 8. Mark Vault as Restored
        vault.status = DataWipeRecoveryVault.STATUS_RESTORED
        vault.restored_at = timezone.now()
        vault.restored_by = user
        vault.save(update_fields=['status', 'restored_at', 'restored_by'])

        return {
            'ok': True,
            'vault_id': vault.vault_id,
            'restored_jobs_count': restored_jobs_count,
            'conflicts_resolved': conflicts_resolved,
            'message': f"Successfully restored {restored_jobs_count} job tickets ({conflicts_resolved} naming conflicts safely resolved with -R suffix).",
        }
