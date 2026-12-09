from django.db import migrations


UPDATED_CCTV_SCHEMA = [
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


def update_cctv_schema(apps, schema_editor):
    CRMLeadCategory = apps.get_model('job_tickets', 'CRMLeadCategory')
    for cat in CRMLeadCategory.objects.filter(code='cctv'):
        cat.fields_schema = UPDATED_CCTV_SCHEMA
        cat.save(update_fields=['fields_schema'])


class Migration(migrations.Migration):

    dependencies = [
        ('job_tickets', '0132_whatsappintegrationsettings_messaging_account_id'),
    ]

    operations = [
        migrations.RunPython(update_cctv_schema, migrations.RunPython.noop),
    ]
