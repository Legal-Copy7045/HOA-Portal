import os

from django.core.wsgi import get_wsgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "core.settings.production")
application = get_wsgi_application()

# gunicorn loads this once in its first process (--preload) and its workers are
# copies of it: none can be read through /proc by a program the site starts to
# open somebody's file (documents/heic.py, documents/pdf_sheets.py).
from core.pdf_reader import shut_out_children  # noqa: E402

shut_out_children()
