import datetime
from decimal import Decimal
from django.db import models
from django.contrib.auth.models import User
from django.urls import reverse
from django.utils import timezone


class CRMDepartment(models.Model):
    """
    Department / Team section for Sales CRM (e.g. CCTV, Solar, Digital Marketing).
    Each department has its own Kanban stages, categories, members, and designated leaders.
    """
    company = models.ForeignKey(
        'job_tickets.CompanyProfile',
        on_delete=models.CASCADE,
        related_name='crm_departments'
    )
    code = models.CharField(max_length=64, db_index=True)
    name = models.CharField(max_length=120)
    color = models.CharField(max_length=32, default='#2563eb')
    display_order = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)
    is_default = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['display_order', 'id']
        unique_together = ('company', 'code')

    def __str__(self):
        return self.name


class CRMDepartmentMember(models.Model):
    """Membership & role (Member vs Leader) of a staff user in a CRMDepartment."""
    ROLE_MEMBER = 'member'
    ROLE_LEADER = 'leader'
    ROLE_CHOICES = [
        (ROLE_MEMBER, 'Member'),
        (ROLE_LEADER, 'Leader (Settings)'),
    ]

    department = models.ForeignKey(
        CRMDepartment,
        on_delete=models.CASCADE,
        related_name='memberships'
    )
    user = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name='crm_department_memberships'
    )
    role = models.CharField(max_length=16, choices=ROLE_CHOICES, default=ROLE_MEMBER)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ('department', 'user')

    def __str__(self):
        return f"{self.user.username} - {self.department.name} ({self.role})"


class CRMLeadCategory(models.Model):
    """
    Configurable product/service categories (e.g. CCTV, Custom PC, Laptops, Networking, Solar, etc.)
    Admin or Department Leader can create, rename, set color, reorder, or deactivate categories.
    """
    company = models.ForeignKey(
        'job_tickets.CompanyProfile',
        on_delete=models.CASCADE,
        related_name='crm_categories'
    )
    department = models.ForeignKey(
        CRMDepartment,
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name='categories'
    )
    code = models.CharField(max_length=64, db_index=True)
    name = models.CharField(max_length=120)
    color = models.CharField(max_length=32, default='#2563eb')
    display_order = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)
    is_system = models.BooleanField(default=False)
    fields_schema = models.JSONField(default=list, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['display_order', 'id']
        unique_together = ('company', 'department', 'code')

    def __str__(self):
        return self.name


class CRMPipelineStage(models.Model):
    """
    Configurable pipeline stages (e.g. New Lead, Survey, Quotation, In Progress, Won, Lost)
    Admin or Department Leader can add new stages, re-order workflow, set closure flags (won/lost), change colors.
    """
    company = models.ForeignKey(
        'job_tickets.CompanyProfile',
        on_delete=models.CASCADE,
        related_name='crm_stages'
    )
    department = models.ForeignKey(
        CRMDepartment,
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name='stages'
    )
    code = models.CharField(max_length=64, db_index=True)
    name = models.CharField(max_length=120)
    color = models.CharField(max_length=32, default='#0284c7')
    display_order = models.PositiveIntegerField(default=0)
    is_won_stage = models.BooleanField(default=False)
    is_lost_stage = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)
    is_system = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['display_order', 'id']
        unique_together = ('company', 'department', 'code')

    def __str__(self):
        return self.name


def get_or_create_default_crm_department(company):
    """Ensure one CRM department exists per main category and return the default department."""
    existing_depts = list(CRMDepartment.objects.filter(company=company).order_by('display_order', 'id'))
    # If only the legacy single 'General / CCTV & Security' placeholder exists with 0 leads, replace it cleanly
    if (
        len(existing_depts) == 1
        and existing_depts[0].code == 'general'
        and existing_depts[0].name == 'General / CCTV & Security'
        and not SalesLead.objects.filter(company=company).exists()
    ):
        existing_depts[0].delete()
        existing_depts = []

    if not existing_depts:
        templates = get_builtin_crm_category_templates()
        created_depts = []
        for idx, tpl in enumerate(templates):
            dept = CRMDepartment.objects.create(
                company=company,
                code=tpl['code'],
                name=tpl['name'],
                color=tpl['color'],
                display_order=tpl['display_order'],
                is_active=True,
                is_default=(idx == 0),
            )
            get_or_create_default_crm_stages(company, department=dept)
            seed_department_categories(company, dept, selected_codes=[tpl['code']])
            created_depts.append(dept)
        return created_depts[0]

    default_dept = next((d for d in existing_depts if d.is_default and d.is_active), None)
    if not default_dept:
        default_dept = next((d for d in existing_depts if d.is_active), existing_depts[0])
        if not default_dept.is_default:
            default_dept.is_default = True
            default_dept.save(update_fields=['is_default'])

    # Backfill any unlinked legacy records into the default department
    CRMLeadCategory.objects.filter(company=company, department__isnull=True).update(department=default_dept)
    CRMPipelineStage.objects.filter(company=company, department__isnull=True).update(department=default_dept)
    SalesLead.objects.filter(company=company, department__isnull=True).update(department=default_dept)
    return default_dept


def get_user_crm_departments(user, company):
    """Return active CRM departments accessible by the user."""
    default_dept = get_or_create_default_crm_department(company)
    all_depts = CRMDepartment.objects.filter(company=company, is_active=True).order_by('display_order', 'id')
    if user and user.is_superuser:
        return list(all_depts)
    if not user or not user.is_authenticated:
        return []
    user_depts = list(all_depts.filter(memberships__user=user).distinct())
    if user_depts:
        return user_depts
    # Fallback for existing staff who have not yet been assigned to a specific department
    return [default_dept]


def user_is_crm_dept_leader(user, department):
    """True if user is superuser or has CRM Settings access for the given CRMDepartment."""
    if not user or not user.is_authenticated:
        return False
    if user.is_superuser:
        return True
    if not department:
        return False
    from job_tickets.access_control import user_has_staff_access

    if not user_has_staff_access(user, 'crm_settings'):
        return False
    return CRMDepartmentMember.objects.filter(
        department=department,
        user=user,
    ).exists()


def get_builtin_crm_category_templates():
    """Return built-in CRM category templates with their custom specification schemas."""
    cctv_schema = [
        {"key": "premises_type", "label": "Premises Type", "type": "select", "options": ["Residential (House/Villa)", "Retail Shop / Store", "Commercial Office", "Warehouse / Factory", "Apartment Complex"], "default": ""},
        {"key": "camera_tech", "label": "Technology", "type": "select", "options": ["HD Analog (AHD/TVI)", "IP PoE (Network)", "WiFi / 4G Wireless"], "default": ""},
        {"key": "storage_hdd", "label": "Storage Capacity", "type": "select", "options": ["500GB (3-7 Days)", "1TB (7-15 Days)", "2TB (15-30 Days)", "4TB (30-60 Days)", "6TB+ Extended"], "default": ""},
        {"key": "dome_count", "label": "Indoor Dome", "type": "number", "default": ""},
        {"key": "bullet_count", "label": "Outdoor Bullet", "type": "number", "default": ""},
        {"key": "camera_count", "label": "Total Cameras", "type": "number", "default": ""},
        {"key": "cable_meters", "label": "Est. Cable (Meters)", "type": "number", "default": ""},
        {"key": "rack_needed", "label": "DVR Wall Rack Needed", "type": "boolean", "default": False},
        {"key": "internet_available", "label": "Internet / Mobile View", "type": "boolean", "default": False},
    ]
    pc_schema = [
        {"key": "purpose", "label": "Usage / Purpose", "type": "select", "options": ["Gaming & Streaming", "Video Editing & Animation", "Coding & AI Development", "Office & Accounting", "CAD & 3D Modeling"], "default": "Gaming & Streaming"},
        {"key": "target_budget", "label": "Target Budget (₹)", "type": "text", "default": ""},
        {"key": "processor", "label": "Processor (CPU)", "type": "text", "default": ""},
        {"key": "ram", "label": "RAM Capacity", "type": "select", "options": ["16GB DDR4/DDR5", "32GB DDR5", "8GB DDR4", "64GB Pro"], "default": "16GB DDR4/DDR5"},
        {"key": "storage_primary", "label": "Primary Storage", "type": "select", "options": ["512GB NVMe SSD", "1TB NVMe SSD", "256GB NVMe SSD", "2TB NVMe SSD"], "default": "512GB NVMe SSD"},
        {"key": "gpu", "label": "Graphics Card (GPU)", "type": "text", "default": ""},
    ]
    laptop_schema = [
        {"key": "condition", "label": "Condition", "type": "select", "options": ["Certified Refurbished / Used", "Brand New (Box Pack)"], "default": "Certified Refurbished / Used"},
        {"key": "purpose", "label": "Usage / Purpose", "type": "text", "default": ""},
        {"key": "preferred_brands", "label": "Preferred Brand(s)", "type": "text", "default": ""},
        {"key": "screen_size", "label": "Screen Size", "type": "select", "options": ["14 Inch", "15.6 Inch", "13.3 Inch Ultrabook", "16+ Inch Creator"], "default": "14 Inch"},
    ]
    networking_schema = [
        {"key": "network_type", "label": "Network Setup", "type": "select", "options": ["Office WiFi & LAN", "Multi-floor Access Points", "Warehouse Mesh WiFi", "Home Structured Cabling"], "default": "Office WiFi & LAN"},
        {"key": "nodes_count", "label": "Number of Nodes / Drops", "type": "number", "default": 1},
        {"key": "router_switch", "label": "Switch / Router Requirement", "type": "text", "default": ""},
        {"key": "cable_requirement", "label": "Cable Type", "type": "select", "options": ["Cat6 UTP", "Cat6A Shielded", "Fiber Optic", "Outdoor Cat6"], "default": "Cat6 UTP"},
    ]
    return [
        {'code': 'cctv', 'name': 'CCTV & Security', 'color': '#2563eb', 'display_order': 1, 'is_system': True, 'fields_schema': cctv_schema},
        {'code': 'custom_pc', 'name': 'Custom Assembled PC', 'color': '#7c3aed', 'display_order': 2, 'is_system': True, 'fields_schema': pc_schema},
        {'code': 'laptop', 'name': 'Laptops & Desktops', 'color': '#0284c7', 'display_order': 3, 'is_system': True, 'fields_schema': laptop_schema},
        {'code': 'networking', 'name': 'Networking & Wi-Fi', 'color': '#059669', 'display_order': 4, 'is_system': False, 'fields_schema': networking_schema},
        {'code': 'general', 'name': 'General Sales', 'color': '#64748b', 'display_order': 5, 'is_system': False, 'fields_schema': []},
    ]


def seed_department_categories(company, department, selected_codes=None, custom_names=None):
    """Create selected built-in template categories and/or custom categories in a department."""
    from django.utils.text import slugify

    templates_by_code = {t['code']: t for t in get_builtin_crm_category_templates()}
    created_or_updated = []
    next_order = (
        CRMLeadCategory.objects.filter(company=company, department=department).count() + 1
    )

    for code in (selected_codes or []):
        tpl = templates_by_code.get(code)
        if not tpl:
            continue
        cat, created = CRMLeadCategory.objects.get_or_create(
            company=company,
            department=department,
            code=tpl['code'],
            defaults={
                'name': tpl['name'],
                'color': tpl['color'],
                'display_order': tpl['display_order'],
                'is_system': tpl['is_system'],
                'is_active': True,
                'fields_schema': tpl['fields_schema'],
            },
        )
        if not created:
            changed = False
            if not cat.is_active:
                cat.is_active = True
                changed = True
            if not cat.fields_schema and tpl['fields_schema']:
                cat.fields_schema = tpl['fields_schema']
                changed = True
            if changed:
                cat.save()
        created_or_updated.append(cat)

    for raw_name in (custom_names or []):
        name = (raw_name or '').strip()
        if not name:
            continue
        base_code = slugify(name).replace('-', '_') or 'category'
        code = base_code
        counter = 1
        while CRMLeadCategory.objects.filter(company=company, department=department, code=code).exists():
            # If a category with the same name already exists, reuse/activate it
            existing = CRMLeadCategory.objects.filter(
                company=company, department=department, name__iexact=name
            ).first()
            if existing:
                if not existing.is_active:
                    existing.is_active = True
                    existing.save(update_fields=['is_active'])
                created_or_updated.append(existing)
                code = None
                break
            code = f"{base_code}_{counter}"
            counter += 1
        if code:
            cat = CRMLeadCategory.objects.create(
                company=company,
                department=department,
                code=code,
                name=name,
                color=department.color or '#2563eb',
                display_order=next_order,
                is_active=True,
                fields_schema=[],
            )
            next_order += 1
            created_or_updated.append(cat)

    return created_or_updated


def get_or_create_default_crm_categories(company, department=None):
    """Ensure at least one category exists for the company/department without duplicating all 5."""
    if department is None:
        department = get_or_create_default_crm_department(company)
    existing = list(
        CRMLeadCategory.objects.filter(company=company, department=department).order_by('display_order', 'id')
    )
    if existing:
        return existing

    templates_by_code = {t['code']: t for t in get_builtin_crm_category_templates()}
    if department.code in templates_by_code:
        return seed_department_categories(company, department, selected_codes=[department.code])

    cat, _ = CRMLeadCategory.objects.get_or_create(
        company=company,
        department=department,
        code='general',
        defaults={
            'name': f'{department.name} Inquiry',
            'color': department.color or '#2563eb',
            'display_order': 1,
            'is_system': False,
            'is_active': True,
            'fields_schema': [],
        },
    )
    return [cat]


def get_or_create_default_crm_stages(company, department=None):
    """Ensure standard 6-stage sales pipeline exists for the company/department."""
    if department is None:
        department = get_or_create_default_crm_department(company)
    defaults = [
        ('new', 'New Lead', '#0284c7', 1, False, False, True),
        ('requirements', 'Requirements / Survey', '#d97706', 2, False, False, True),
        ('quote_sent', 'Quotation Sent', '#7c3aed', 3, False, False, True),
        ('in_progress', 'In Progress / Installation', '#c026d3', 4, False, False, True),
        ('won', 'Won / Completed', '#16a34a', 5, True, False, True),
        ('lost', 'Lost / Dropped', '#dc2626', 6, False, True, True),
    ]
    stages = []
    for code, name, color, order, is_won, is_lost, is_sys in defaults:
        stg, _ = CRMPipelineStage.objects.get_or_create(
            company=company,
            department=department,
            code=code,
            defaults={
                'name': name,
                'color': color,
                'display_order': order,
                'is_won_stage': is_won,
                'is_lost_stage': is_lost,
                'is_system': is_sys,
                'is_active': True,
            }
        )
        stages.append(stg)
    return stages


class SalesLead(models.Model):
    class Category(models.TextChoices):
        CCTV = 'cctv', 'CCTV & Security'
        CUSTOM_PC = 'custom_pc', 'Custom Assembled PC'
        LAPTOP = 'laptop', 'Laptops & Desktops'
        NETWORKING = 'networking', 'Networking & Wi-Fi'
        GENERAL = 'general', 'General Sales'

    class Stage(models.TextChoices):
        NEW = 'new', 'New Lead'
        REQUIREMENTS = 'requirements', 'Requirements / Survey'
        QUOTE_SENT = 'quote_sent', 'Quotation Sent'
        IN_PROGRESS = 'in_progress', 'In Progress / Installation'
        WON = 'won', 'Won / Completed'
        LOST = 'lost', 'Lost / Dropped'

    class Priority(models.TextChoices):
        HOT = 'hot', 'High'
        WARM = 'warm', 'Medium'
        COLD = 'cold', 'Low'

    class LeadSource(models.TextChoices):
        WALK_IN = 'walk_in', 'Walk-in'
        PHONE_CALL = 'phone_call', 'Phone Call'
        WHATSAPP = 'whatsapp', 'Direct WhatsApp'
        META_AD = 'meta_ad', 'Meta Ad (WhatsApp / FB / IG)'
        WEBSITE = 'website', 'Website'
        REFERRAL = 'referral', 'Referral'
        OTHER = 'other', 'Other'

    class ReferralType(models.TextChoices):
        NONE = 'none', 'No Referral'
        STAFF = 'staff', 'Internal Staff'
        EXTERNAL = 'external', 'External / Non-Staff'

    company = models.ForeignKey(
        'job_tickets.CompanyProfile',
        on_delete=models.CASCADE,
        related_name='sales_leads'
    )
    department = models.ForeignKey(
        CRMDepartment,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='sales_leads'
    )
    lead_code = models.CharField(max_length=32, unique=True, db_index=True)
    title = models.CharField(max_length=200, help_text="Short summary of the inquiry")
    category = models.CharField(
        max_length=64,
        blank=True,
        default='',
        db_index=True
    )

    # Linked directly to existing Client directory
    client = models.ForeignKey(
        'job_tickets.Client',
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='sales_leads'
    )
    customer_name = models.CharField(max_length=150)
    customer_phone = models.CharField(max_length=20, db_index=True)
    customer_email = models.EmailField(blank=True)
    site_location = models.CharField(max_length=255, blank=True, help_text="Site address / location")

    # Stage, Priority & Valuation
    stage = models.CharField(
        max_length=64,
        default='new',
        db_index=True
    )
    priority = models.CharField(
        max_length=16,
        choices=Priority.choices,
        default=Priority.WARM
    )
    deal_value = models.DecimalField(max_digits=12, decimal_places=2, default=0.00)
    next_follow_up = models.DateField(null=True, blank=True, db_index=True)

    # Dynamic structured specifications for CCTV, Custom PC, Laptops, etc.
    requirements_data = models.JSONField(default=dict, blank=True)

    # Quotation Information (External quotation file upload or internal notes)
    quotation_number = models.CharField(max_length=64, blank=True)
    quotation_file = models.FileField(upload_to='crm_quotations/%Y/%m/', null=True, blank=True)
    quotation_notes = models.TextField(blank=True)

    # Closure Details
    external_invoice_number = models.CharField(max_length=64, blank=True, help_text="e.g. Invoice #")
    lost_reason = models.CharField(max_length=255, blank=True)

    assigned_to = models.ForeignKey(
        User,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='assigned_sales_leads'
    )
    lead_source = models.CharField(
        max_length=32,
        choices=LeadSource.choices,
        default=LeadSource.WALK_IN,
        db_index=True,
    )
    referral_type = models.CharField(
        max_length=20,
        choices=ReferralType.choices,
        default=ReferralType.NONE,
        db_index=True,
    )
    referred_by_user = models.ForeignKey(
        User,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='referred_sales_leads',
    )
    referral_name = models.CharField(max_length=150, blank=True, default='')
    referral_phone = models.CharField(max_length=20, blank=True, default='')
    created_by = models.ForeignKey(
        User,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='created_sales_leads'
    )
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    # Soft deletion & archive tracking
    is_deleted = models.BooleanField(default=False, db_index=True)
    deleted_at = models.DateTimeField(null=True, blank=True)
    deleted_by = models.ForeignKey(
        User,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='deleted_sales_leads'
    )
    deletion_reason = models.TextField(blank=True, help_text="Reason why the lead was deleted / archived")

    # Lead Transfer & Handover State
    transfer_to = models.ForeignKey(
        User,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='received_lead_transfers'
    )
    transfer_status = models.CharField(
        max_length=20,
        blank=True,
        default='',
        choices=[
            ('', 'No Transfer'),
            ('pending', 'Pending Acceptance'),
            ('accepted', 'Accepted'),
            ('declined', 'Declined'),
            ('cancelled', 'Cancelled / Revoked'),
        ],
        db_index=True
    )
    transfer_notes = models.TextField(blank=True, help_text="Handover notes from initiating staff")
    transfer_requested_at = models.DateTimeField(null=True, blank=True)
    transfer_requested_by = models.ForeignKey(
        User,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='initiated_lead_transfers'
    )

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f"[{self.lead_code}] {self.customer_name} - {self.category_name}"

    def save(self, *args, **kwargs):
        if not self.lead_code:
            now = timezone.now()
            date_prefix = now.strftime('LD-%y%m%d')
            count = SalesLead.objects.filter(lead_code__startswith=date_prefix).count() + 1
            self.lead_code = f"{date_prefix}-{count:03d}"
            while SalesLead.objects.filter(lead_code=self.lead_code).exists():
                count += 1
                self.lead_code = f"{date_prefix}-{count:03d}"
        super().save(*args, **kwargs)

    @property
    def is_transfer_pending(self):
        return self.transfer_status == 'pending' and self.transfer_to_id is not None

    def can_user_edit(self, user):
        if not user or not user.is_authenticated:
            return False
        if user.is_superuser:
            return True
        return self.assigned_to_id == user.id and not self.is_deleted

    @property
    def category_obj(self):
        options = CRMLeadCategory.objects.filter(company_id=self.company_id, code=self.category)
        if self.department_id:
            return options.filter(department_id=self.department_id).first()
        return options.filter(department__isnull=True).first() or options.filter(department__is_default=True).first()

    @property
    def category_name(self):
        cat = self.category_obj
        if cat:
            return cat.name
        mapping = {
            'cctv': 'CCTV & Security',
            'custom_pc': 'Custom Assembled PC',
            'laptop': 'Laptops & Desktops',
            'networking': 'Networking & Wi-Fi',
            'general': 'General Sales',
        }
        return mapping.get(self.category, self.category.replace('_', ' ').title())

    @property
    def category_color(self):
        cat = self.category_obj
        if cat and cat.color:
            return cat.color
        mapping = {
            'cctv': '#2563eb',
            'custom_pc': '#7c3aed',
            'laptop': '#0284c7',
            'networking': '#059669',
            'general': '#64748b',
        }
        return mapping.get(self.category, '#64748b')

    @property
    def stage_obj(self):
        options = CRMPipelineStage.objects.filter(company_id=self.company_id, code=self.stage)
        if self.department_id:
            return options.filter(department_id=self.department_id).first()
        return options.filter(department__isnull=True).first() or options.filter(department__is_default=True).first()

    @property
    def stage_name(self):
        stg = self.stage_obj
        if stg:
            return stg.name
        mapping = {
            'new': 'New Lead',
            'requirements': 'Requirements / Survey',
            'quote_sent': 'Quotation Sent',
            'in_progress': 'In Progress / Installation',
            'won': 'Won / Completed',
            'lost': 'Lost / Dropped',
        }
        return mapping.get(self.stage, self.stage.replace('_', ' ').title())

    @property
    def stage_color(self):
        stg = self.stage_obj
        if stg and stg.color:
            return stg.color
        mapping = {
            'new': '#0284c7',
            'requirements': '#d97706',
            'quote_sent': '#7c3aed',
            'in_progress': '#c026d3',
            'won': '#16a34a',
            'lost': '#dc2626',
        }
        return mapping.get(self.stage, '#64748b')

    @property
    def is_closed_won(self):
        stg = self.stage_obj
        if stg:
            return stg.is_won_stage
        return self.stage == 'won'

    @property
    def is_closed_lost(self):
        stg = self.stage_obj
        if stg:
            return stg.is_lost_stage
        return self.stage == 'lost'

    @property
    def is_closed(self):
        return self.is_closed_won or self.is_closed_lost

    @property
    def allows_follow_up_reminders(self):
        """
        Follow-up reminders apply to active leads and Won leads with pending balance (> 0).
        Lost leads and fully settled Won leads do not trigger follow-up reminders.
        """
        if self.is_closed_lost:
            return False
        if self.is_closed_won:
            return self.balance_amount > Decimal('0.00')
        return True

    @property
    def is_overdue(self):
        if self.next_follow_up and self.allows_follow_up_reminders:
            return self.next_follow_up < timezone.localdate()
        return False

    @property
    def overdue_days(self):
        if self.is_overdue and self.next_follow_up:
            return (timezone.localdate() - self.next_follow_up).days
        return 0

    @property
    def is_due_today(self):
        if self.next_follow_up and self.allows_follow_up_reminders:
            return self.next_follow_up == timezone.localdate()
        return False

    @property
    def total_paid(self):
        """Sum of all recorded installment payments."""
        return sum((p.amount for p in self.payments.all()), Decimal('0.00'))

    @property
    def balance_amount(self):
        """Remaining balance due from customer."""
        deal = self.deal_value or Decimal('0.00')
        return max(Decimal('0.00'), deal - self.total_paid)

    @property
    def payment_status(self):
        """
        Status identifier:
        - 'unpaid': 0 paid
        - 'partial': > 0 and < deal_value
        - 'paid': >= deal_value and deal_value > 0
        - 'overpaid': total_paid > deal_value
        """
        paid = self.total_paid
        deal = self.deal_value or Decimal('0.00')
        if deal <= Decimal('0.00') and paid <= Decimal('0.00'):
            return 'unpaid'
        if paid <= Decimal('0.00'):
            return 'unpaid'
        if paid < deal:
            return 'partial'
        if paid == deal:
            return 'paid'
        return 'overpaid'

    @property
    def payment_progress_pct(self):
        """Percentage of deal value collected (0 to 100)."""
        deal = self.deal_value or Decimal('0.00')
        if deal <= Decimal('0.00'):
            return 100 if self.total_paid > Decimal('0.00') else 0
        return min(100, int(round((self.total_paid / deal) * 100)))


class LeadActivityLog(models.Model):
    lead = models.ForeignKey(SalesLead, on_delete=models.CASCADE, related_name='activity_logs')
    user = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL)
    action_type = models.CharField(max_length=32, default='note')  # note, stage_change, quote_uploaded, created
    note = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f"{self.lead.lead_code} - {self.action_type} - {self.created_at.strftime('%d %b %H:%M')}"


class LeadStickyNote(models.Model):
    COLOR_CHOICES = (
        ('yellow', 'Classic Yellow'),
        ('green', 'Mint Green'),
        ('pink', 'Pastel Pink'),
        ('blue', 'Sky Blue'),
        ('purple', 'Lilac Purple'),
        ('dark', 'Charcoal Dark'),
    )

    lead = models.ForeignKey(SalesLead, on_delete=models.CASCADE, related_name='sticky_notes')
    created_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL)
    color = models.CharField(max_length=20, choices=COLOR_CHOICES, default='yellow')
    content = models.TextField(blank=True, help_text="Rich HTML / text content of the note")
    checklist_data = models.JSONField(default=list, blank=True, help_text="List of sub-items [{'text': str, 'done': bool}]")
    is_pinned = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-is_pinned', '-updated_at', '-id']

    def __str__(self):
        return f"Sticky Note #{self.id} for {self.lead.lead_code} ({self.color})"


class LeadPayment(models.Model):
    PAYMENT_METHOD_CASH = 'cash'
    PAYMENT_METHOD_UPI = 'upi'
    PAYMENT_METHOD_BANK = 'bank_transfer'
    PAYMENT_METHOD_CHEQUE = 'cheque'
    PAYMENT_METHOD_CARD = 'card'

    METHOD_CHOICES = [
        (PAYMENT_METHOD_CASH, 'Cash'),
        (PAYMENT_METHOD_UPI, 'UPI / GPay / PhonePe'),
        (PAYMENT_METHOD_BANK, 'Bank Transfer / NEFT / IMPS'),
        (PAYMENT_METHOD_CHEQUE, 'Cheque'),
        (PAYMENT_METHOD_CARD, 'Debit / Credit Card'),
    ]

    lead = models.ForeignKey(
        SalesLead,
        on_delete=models.CASCADE,
        related_name='payments'
    )
    payment_code = models.CharField(max_length=32, unique=True, db_index=True)
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    payment_date = models.DateField(default=timezone.localdate, db_index=True)
    payment_method = models.CharField(
        max_length=20,
        choices=METHOD_CHOICES,
        default=PAYMENT_METHOD_UPI
    )
    financial_account = models.ForeignKey(
        'job_tickets.FinancialAccount',
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='crm_lead_payments',
        help_text="Cash Drawer or Bank Account credited"
    )
    account_transaction = models.ForeignKey(
        'job_tickets.AccountTransaction',
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='crm_lead_payment_records',
        help_text="Linked deposit transaction in financial account"
    )
    reference_no = models.CharField(max_length=100, blank=True, help_text="Transaction UTR / Cheque # / Ref")
    notes = models.TextField(blank=True, help_text="e.g. 50% advance for CCTV installation")
    receipt_file = models.FileField(upload_to='crm_payment_receipts/%Y/%m/', null=True, blank=True)
    created_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-payment_date', '-id']

    def __str__(self):
        return f"[{self.payment_code}] Rs.{self.amount} for {self.lead.lead_code} ({self.get_payment_method_display()})"

    def save(self, *args, **kwargs):
        if not self.payment_code:
            now = timezone.now()
            date_prefix = now.strftime('PAY-%y%m%d')
            count = LeadPayment.objects.filter(payment_code__startswith=date_prefix).count() + 1
            self.payment_code = f"{date_prefix}-{count:03d}"
            while LeadPayment.objects.filter(payment_code=self.payment_code).exists():
                count += 1
                self.payment_code = f"{date_prefix}-{count:03d}"
        super().save(*args, **kwargs)


class LeadCameraAnglePhoto(models.Model):
    """
    Site survey and coverage photo for a specific CCTV camera angle.
    Used strictly when SalesLead category is 'cctv'.
    """
    lead = models.ForeignKey(
        SalesLead,
        on_delete=models.CASCADE,
        related_name='camera_photos'
    )
    camera_label = models.CharField(
        max_length=120,
        help_text="e.g. Camera 1: Main Entrance, Front Gate, Cash Counter"
    )
    coverage_notes = models.TextField(
        blank=True,
        help_text="Field of view, blind spots, lens specifications, mounting height, or night vision notes"
    )
    image = models.ImageField(upload_to='crm_camera_photos/%Y/%m/', blank=True, null=True)
    image_name = models.CharField(max_length=255, blank=True)
    image_content_type = models.CharField(max_length=100, blank=True)
    image_data = models.BinaryField(blank=True, null=True)
    uploaded_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['created_at', 'id']

    def __str__(self):
        return f"{self.lead.lead_code} - {self.camera_label}"

    @property
    def photo_url(self):
        if self.image_data:
            return reverse('crm_lead_camera_photo_file', args=[self.lead_id, self.id])
        if self.image:
            return self.image.url
        return ''


class CRMNotification(models.Model):
    """In-app and in-browser notification events for Sales CRM."""
    class EventType(models.TextChoices):
        DUE_TODAY = 'due_today', 'Follow-up Due Today'
        OVERDUE = 'overdue', 'Follow-up Overdue'
        LEAD_ASSIGNED = 'lead_assigned', 'Lead Assigned'
        TRANSFER_REQUEST = 'transfer_request', 'Lead Transfer Request'
        TRANSFER_ACCEPTED = 'transfer_accepted', 'Lead Transfer Accepted'
        WHATSAPP_PENDING_LEAD = 'whatsapp_pending_lead', 'New WhatsApp / Meta Ad Lead'
        LEAD_NOTE = 'lead_note', 'Lead Note / Mention'
        STAGE_UPDATED = 'stage_updated', 'Lead Stage Updated'

    recipient = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name='crm_notifications',
        db_index=True,
    )
    lead = models.ForeignKey(
        SalesLead,
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name='notifications',
    )
    actor = models.ForeignKey(
        User,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='sent_crm_notifications',
    )
    event_type = models.CharField(
        max_length=32,
        choices=EventType.choices,
        default=EventType.LEAD_ASSIGNED,
        db_index=True,
    )
    title = models.CharField(max_length=180)
    message = models.TextField(blank=True, default='')
    action_url = models.CharField(max_length=300, blank=True, default='')
    dedupe_key = models.CharField(max_length=120, blank=True, default='', db_index=True)
    is_read = models.BooleanField(default=False, db_index=True)
    read_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ['-created_at', '-id']
        indexes = [
            models.Index(fields=['recipient', 'is_read', '-created_at']),
        ]

    def __str__(self):
        return f"[{self.event_type}] -> {self.recipient}: {self.title}"


def create_crm_notification(
    *,
    recipient,
    title: str,
    message: str = '',
    event_type: str = CRMNotification.EventType.LEAD_ASSIGNED,
    lead: SalesLead | None = None,
    actor=None,
    action_url: str = '',
    dedupe_key: str = '',
):
    """Create a Sales CRM notification for a recipient, respecting optional deduplication."""
    if not recipient or not getattr(recipient, 'is_active', False):
        return None
    if dedupe_key and CRMNotification.objects.filter(recipient=recipient, dedupe_key=dedupe_key).exists():
        return None
    resolved_url = (action_url or '').strip()
    if not resolved_url and lead is not None:
        resolved_url = reverse('crm_lead_detail', args=[lead.id])
    return CRMNotification.objects.create(
        recipient=recipient,
        lead=lead,
        actor=actor,
        event_type=event_type,
        title=(title or '')[:180],
        message=message or '',
        action_url=resolved_url[:300],
        dedupe_key=(dedupe_key or '')[:120],
    )


def filter_follow_up_eligible_leads(qs, *, won_stage_codes=None, lost_stage_codes=None):
    """
    Keep leads eligible for follow-up reminders:
    - All active (non-won, non-lost) leads, AND
    - Won leads with pending balance (deal_value > total_paid).
    Excludes Lost leads and fully-paid Won leads.
    """
    from django.db.models.functions import Coalesce
    won_codes = list(won_stage_codes or ['won'])
    lost_codes = list(lost_stage_codes or ['lost'])
    return qs.exclude(stage__in=lost_codes).annotate(
        _paid_total=Coalesce(models.Sum('payments__amount'), Decimal('0.00'))
    ).filter(
        ~models.Q(stage__in=won_codes) | models.Q(deal_value__gt=models.F('_paid_total'))
    )


def with_crm_outcome(qs):
    # Stage codes are unique within a department, not across the company.
    from django.db.models import OuterRef, Subquery, Case, When, Value, CharField
    from django.db.models.functions import Coalesce
    stages = CRMPipelineStage.objects.filter(
        company_id=OuterRef('company_id'), code=OuterRef('stage')
    ).annotate(outcome=Case(
        When(is_lost_stage=True, then=Value('lost')),
        When(is_won_stage=True, then=Value('won')),
        default=Value('active'), output_field=CharField(),
    ))
    legacy = Coalesce(
        Subquery(stages.filter(department__isnull=True).values('outcome')[:1]),
        Subquery(stages.filter(department__is_default=True).values('outcome')[:1]),
    )
    return qs.annotate(crm_outcome=Coalesce(
        Case(When(department__isnull=True, then=legacy),
             default=Subquery(stages.filter(department_id=OuterRef('department_id')).values('outcome')[:1])),
        Case(When(stage='won', then=Value('won')), When(stage='lost', then=Value('lost')),
             default=Value('active'), output_field=CharField()),
    ))


def sync_due_and_overdue_notifications_for_user(user, company=None) -> int:
    """
    Lazily ensure today's Due Today and Overdue CRM notifications exist for `user`
    (at most once per lead per day via dedupe_key).
    Includes active leads and Won leads with pending balance (> 0).
    """
    if not user or not getattr(user, 'is_authenticated', False) or not getattr(user, 'is_active', False):
        return 0

    today = timezone.localdate()
    from django.db.models.functions import Coalesce
    qs = with_crm_outcome(SalesLead.objects.filter(
        is_deleted=False, assigned_to=user, next_follow_up__lte=today,
    )).annotate(_paid_total=Coalesce(models.Sum('payments__amount'), Decimal('0.00'))).filter(
        models.Q(crm_outcome='active') |
        models.Q(crm_outcome='won', deal_value__gt=models.F('_paid_total'))
    )
    if company is not None:
        qs = qs.filter(company=company)

    leads = list(qs.only('id', 'lead_code', 'customer_name', 'title', 'next_follow_up'))
    if not leads:
        return 0

    date_tag = today.isoformat()
    candidate_keys = []
    for lead in leads:
        ev = CRMNotification.EventType.DUE_TODAY if lead.next_follow_up == today else CRMNotification.EventType.OVERDUE
        candidate_keys.append(f"{ev}:{lead.id}:{date_tag}")

    existing_keys = set(
        CRMNotification.objects.filter(recipient=user, dedupe_key__in=candidate_keys).values_list('dedupe_key', flat=True)
    )

    to_create = []
    for lead in leads:
        is_today = (lead.next_follow_up == today)
        ev = CRMNotification.EventType.DUE_TODAY if is_today else CRMNotification.EventType.OVERDUE
        d_key = f"{ev}:{lead.id}:{date_tag}"
        if d_key in existing_keys:
            continue
        cust = lead.customer_name or lead.lead_code
        if is_today:
            title = f"Follow-up Due Today: {cust}"
            msg = f"Lead #{lead.lead_code} ({lead.title}) has a follow-up scheduled for today."
        else:
            days_late = (today - lead.next_follow_up).days
            title = f"Overdue Follow-up ({days_late}d): {cust}"
            msg = f"Lead #{lead.lead_code} ({lead.title}) follow-up was due on {lead.next_follow_up.strftime('%d %b %Y')}."
        to_create.append(
            CRMNotification(
                recipient=user,
                lead=lead,
                event_type=ev,
                title=title[:180],
                message=msg,
                action_url=reverse('crm_lead_detail', args=[lead.id])[:300],
                dedupe_key=d_key[:120],
            )
        )

    if not to_create:
        return 0
    CRMNotification.objects.bulk_create(to_create)
    return len(to_create)




