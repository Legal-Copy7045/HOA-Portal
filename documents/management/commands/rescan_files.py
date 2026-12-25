"""Scan every stored file again and record the result (security review C2).

    python manage.py rescan_files --actor you@example.org --reason "signatures updated"

Run after enabling a scanner or after its signatures update. Each result is a
new append-only scan record; the newest one decides whether the file can be
downloaded, so a file found infected later is blocked immediately. Audited as
a break-glass command (shown on the board's sysadmin activity page). Files
removed by records retention are left out; one that can't be opened keeps its
last result, is counted, and never stops the rest.
"""

import logging

from core.breakglass import BreakGlassCommand
from core.scoping import system_access
from documents.models import (
    Attachment,
    AttachmentScan,
    DocumentDisposal,
    DocumentVersion,
    ScanResult,
    VersionScan,
)
from documents.scanning import detail_of, scan

logger = logging.getLogger(__name__)


class Command(BreakGlassCommand):
    help = "Re-scan all documents and attachments with the configured scanner."
    command_name = "rescan_files"

    def handle(self, *args, **opts):
        actor = self.resolve_actor(opts)
        counts = dict.fromkeys(ScanResult.values, 0)
        self.unreadable = 0
        with system_access("rescan files"):
            versions = list(
                DocumentVersion.objects.exclude(
                    pk__in=DocumentDisposal.objects.values("version_id")
                )
            )
            attachments = list(Attachment.objects.all())
        for version in versions:
            outcome = self._scan(version)
            if outcome is None:
                continue
            result, scanner = outcome
            VersionScan.objects.create(
                version=version, result=result, scanner=scanner, detail=detail_of(outcome)
            )
            counts[result] += 1
        for attachment in attachments:
            outcome = self._scan(attachment)
            if outcome is None:
                continue
            result, scanner = outcome
            AttachmentScan.objects.create(
                attachment=attachment, result=result, scanner=scanner, detail=detail_of(outcome)
            )
            counts[result] += 1
        # Register files still kept from an import (D54).
        from community.models import RegisterImport, RegisterImportScan

        registers = [
            r for r in RegisterImport.objects.filter(file_removed_at__isnull=True) if r.has_file
        ]
        for record in registers:
            outcome = self._scan(record)
            if outcome is None:
                continue
            result, scanner = outcome
            RegisterImportScan.objects.create(
                register_import=record, result=result, scanner=scanner
            )
            counts[result] += 1
        # Home neighbors files still kept from an import (D176).
        from arc.models import NeighborImport, NeighborImportScan

        for record in [
            r for r in NeighborImport.objects.filter(file_removed_at__isnull=True) if r.has_file
        ]:
            outcome = self._scan(record)
            if outcome is None:
                continue
            result, scanner = outcome
            NeighborImportScan.objects.create(
                neighbor_import=record, result=result, scanner=scanner
            )
            counts[result] += 1
        self.audit(actor, opts, target_id=f"{len(versions)}+{len(attachments)}+{len(registers)}")
        self.stdout.write(", ".join(f"{k}: {v}" for k, v in counts.items()))
        if counts[ScanResult.INFECTED]:
            self.stdout.write("Infected files are now blocked from download.")
        if self.unreadable:
            self.stdout.write(
                f"{self.unreadable} file(s) could not be opened and keep their last result: run "
                "it again once the file store answers."
            )

    def _scan(self, record):
        """The scan's outcome, or None when the file can't be opened or read."""
        try:
            with record.file.open("rb") as fh:
                return scan(fh)
        except Exception as exc:  # a missing file, or the file store's own errors
            logger.warning("documents.rescan_unreadable", extra={"exc_type": type(exc).__name__})
            self.unreadable += 1
            return None
