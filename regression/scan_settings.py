"""Settings for the weekly outside scan's demo site (0.124.0, regression/weekly_scan.py).

The page stage's settings (local settings, DEBUG off, the fictional demo community, no
outbound mail), plus the one address the scanners use: the job container's own address
on the job's network (SCAN_HOST), so ZAP and Nuclei in their own containers can reach it.
"""

import ipaddress
import os

from regression.page_settings import *  # noqa: F403

_scan_host = os.environ.get("SCAN_HOST", "")
if _scan_host:
    # An address only (never a name or a wildcard): the job container's own.
    ipaddress.ip_address(_scan_host)
    ALLOWED_HOSTS = [*ALLOWED_HOSTS, _scan_host]  # noqa: F405
