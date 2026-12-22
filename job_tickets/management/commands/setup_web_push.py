import os
from django.conf import settings
from django.core.management.base import BaseCommand
from py_vapid import Vapid


class Command(BaseCommand):
    help = 'Create a persistent Web Push signing key without replacing an existing one.'

    def handle(self, **options):
        key = Vapid()
        key.generate_keys()
        try:
            with os.fdopen(os.open(settings.WEB_PUSH_KEY, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'wb') as f:
                f.write(key.private_pem())
        except FileExistsError:
            self.stdout.write('Kept existing Web Push signing key.')
            return
        self.stdout.write('Created Web Push signing key.')
