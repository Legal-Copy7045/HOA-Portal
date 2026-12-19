"""The guarded server tasks of decision D136 (what each does, whether a
board member approves it, what is typed): data only, shared by
core.host_tasks and core.browser_ops."""

from __future__ import annotations

from dataclasses import dataclass

from core.models import HostTask

Kind = HostTask.Kind


@dataclass(frozen=True)
class Guarded:
    kind: str
    label: str
    effect: str  # what the confirmation page says happens
    word: str = ""  # typed to confirm ("" = a tick box)
    approval: bool = True  # a board member who did not ask approves
    # A fresh passkey or authenticator check (D168: only server secrets,
    # the recovery kit, removing files and Ubuntu Pro on Keys and connections).
    fresh: bool = True
    # A secret typed for the agent after approval: "token" (required) or
    # "key" (optional: an earlier secret key from the password manager).
    input: str = ""
    stales_kit: bool = False  # the recovery kit no longer matches afterwards
    # The test box (D132): offered only on production, or only on the test box.
    production_only: bool = False
    test_only: bool = False
    # D178: offered only on a POC install (DEPLOYMENT_STAGE=poc), never on
    # the test box; gone once the server is the production site.
    poc_only: bool = False
    # A reason is typed with the request (shown on it, emailed to the board).
    reason: bool = False
    # D198: offered only off the production stage (the POC and the test box).
    preview_only: bool = False


GUARDED: dict[str, Guarded] = {
    g.kind: g
    for g in (
        Guarded(
            Kind.ROTATE_SECRET_KEY,
            "Rotate the Django secret key",
            "The server makes a new secret key, keeps the old one as a fallback (so "
            "secret ballots waiting to be counted and links already sent keep working) "
            "and restarts the web server and the worker. Everyone, you included, is "
            "signed out and signs in again. The portal is unavailable for about a minute.",
            word="ROTATE",
            stales_kit=True,
        ),
        Guarded(
            Kind.ROTATE_DB_PASSWORD,
            "Rotate the database passwords",
            "The server gives the portal's database roles new passwords (Postgres only "
            "ever receives a hashed verifier), writes them to the server's settings and "
            "restarts the web server and the worker; if the portal does not come back, "
            "the old passwords are put back. About a minute without the portal.",
            word="ROTATE",
            stales_kit=True,
        ),
        Guarded(
            Kind.ROTATE_KEK,
            "Rotate the key-encryption key",
            "The server makes a new CREDENTIALS_KEK and a new key for the web server "
            "(CREDENTIALS_WEB_KEK). First every saved service key is checked; then each is "
            "sealed again under the new keys in one transaction, the portal restarts with "
            "them and every key is checked again. If anything fails, the old keys stay in "
            "use and nothing is lost. The old keys are then removed: download a new "
            "recovery kit afterwards.",
            word="ROTATE",
            stales_kit=True,
        ),
        Guarded(
            Kind.REPLACE_TUNNEL_TOKEN,
            "Replace the Cloudflare tunnel token",
            "After a board member approves, you paste the new token from the Cloudflare "
            "dashboard once. It is sealed to the server's own key in your browser's "
            "request and never stored; the server puts it in place and restarts the "
            "tunnel. If the tunnel does not connect within two minutes, the old token is "
            "put back. The site is unreachable while the tunnel restarts.",
            word="REPLACE",
            input="token",
            stales_kit=True,
        ),
        Guarded(
            Kind.RESTORE_SECRET_KEY,
            "Bring back an earlier secret key",
            "For a vote that cannot close because secret ballots waiting to be counted "
            "were sealed with an earlier secret key (a ballot-pool key error). The server "
            "adds the earlier keys it kept when the key was rotated here as fallbacks, and "
            "optionally one you paste from the password manager, then restarts the web "
            "server and the worker. Nobody is signed out.",
            word="RESTORE",
            input="key",
        ),
        Guarded(
            Kind.TUNNEL_ORPHANS,
            "Disconnect an extra tunnel container",
            "The server stops and removes Cloudflare tunnel connectors that are not the "
            "portal's own (a container started by hand, or a cloudflared service installed "
            "on the server), so every visitor reaches the portal through its own tunnel. "
            "The portal's tunnel keeps running.",
            approval=False,
            fresh=False,  # D168: routine
        ),
        Guarded(
            Kind.FILES_TO_R2,
            "Move files to Cloudflare R2",
            "Every stored file is copied to the R2 bucket saved on Keys and connections and "
            "checked (count and SHA-256 of each file). Only then does the portal switch to "
            "R2 (a restart of about a minute). The local copies stay until you remove them, "
            "so you can move back.",
            word="MOVE",
            approval=False,
            fresh=False,  # D168: routine
        ),
        Guarded(
            Kind.FILES_TO_LOCAL,
            "Move files back to the server",
            "Files added in R2 since the move are copied back to the server's own file store "
            "and checked, then the portal switches back (a restart of about a minute). R2 "
            "keeps its copies.",
            word="MOVE",
            approval=False,
            fresh=False,  # D168: routine
        ),
        Guarded(
            Kind.FILES_REMOVE_LOCAL,
            "Remove the local copies of files",
            "Every file is checked once more in R2 (same SHA-256), then the server's own "
            "copies are deleted and its file store stops. After this the portal can no "
            "longer move back to the server's file store.",
            word="REMOVE",
        ),
        Guarded(
            Kind.REPAIR_AGENT,
            "Repair the update agent",
            "Re-installs and starts the server's update agent. When the agent itself is "
            "stopped, the server's health check timer picks this request up instead.",
            approval=False,
            fresh=False,
        ),
        Guarded(
            Kind.REPAIR_HEALTH_TIMER,
            "Repair the health check timer",
            "Re-installs the server's 10-minute health check, which also watches the update agent.",
            approval=False,
            fresh=False,
        ),
        Guarded(
            Kind.LIVEPATCH_ON,
            "Turn on Livepatch",
            "The Ubuntu Pro token saved on Keys and connections is handed to the server, "
            "sealed for its own key; the server attaches Ubuntu Pro with it and turns on "
            "Livepatch, which applies kernel security fixes without a restart. The token is "
            "never shown or logged.",
            approval=False,  # the token's own save waited for a board member (D93)
        ),
        Guarded(
            Kind.LIVEPATCH_OFF,
            "Detach Ubuntu Pro",
            "The server is detached from Ubuntu Pro: Livepatch stops and kernel fixes then "
            "need a restart of the server. The token stays saved until it is removed on Keys "
            "and connections.",
        ),
        Guarded(
            Kind.REBOOT_SERVER,
            "Restart the server",
            "The whole server restarts (not only the portal), for kernel and security updates "
            "that need it. The portal stops cleanly first and is unavailable for a few "
            "minutes; everything starts again by itself, and this page shows when it is back. "
            "Never while a backup, a restore or an update is running.",
            word="RESTART",
            approval=False,
            fresh=False,  # D168: routine
        ),
        Guarded(
            Kind.RECOVERY_KIT,
            "Make a recovery kit",
            "The server puts the keys a new server needs to open the backups (the backup "
            "encryption key, its signing key and CREDENTIALS_KEK) and the off-site bucket's name, "
            "endpoint and read-only key (never the write key) with recovery steps into one "
            "file, encrypted with the passphrase you choose. You download it once "
            "within 24 hours and keep it in the password manager.",
        ),
        Guarded(
            Kind.RESTORE_KIT,
            "Restore from a recovery kit",
            "On a new server: the server opens the kit with its passphrase and puts the "
            "backup key and CREDENTIALS_KEK in place (keys already saved here are sealed "
            "again under it first), and the off-site read-only key the kit carries. Then "
            "restore the newest off-site backup.",
            word="RESTORE",
            stales_kit=True,
        ),
        # 0.52.0: a backup now instead of waiting for the nightly one (for
        # example, to test a fresh backup with the disaster recovery test).
        # The same task the schedule asks for; a person starts it from its page.
        Guarded(
            Kind.BACKUP,
            "Back up now",
            "The server takes a backup straight away, the same way as the nightly one: an "
            "encrypted copy of the database and every uploaded file with its row-count "
            "manifest, kept on the server and copied off-site when that is set up. The site "
            "stays up; it usually takes a few minutes. Never while another backup, a restore, "
            "a restore drill or another server task is running: the server checks first and "
            "says so. Old backups are then cleaned up as the backup schedule says.",
            word="BACKUP",
            approval=False,
            fresh=False,  # D168: routine
        ),
        Guarded(
            Kind.DR_TEST,
            "Disaster recovery test",
            "The server fetches the newest off-site backup with the bucket's read-only key, "
            "restores it into a throwaway database and file area on this server (never the "
            "live portal), checks it (migrations, row counts against the backup's manifest, "
            "a sample of files, the append-only protections), times it against the 2-hour "
            "target and removes the copy whatever happens. The site stays up; it uses extra "
            "disk and memory for a few minutes. It runs by itself once a quarter.",
            word="TEST",
            approval=False,
            fresh=False,  # D168: routine
        ),
        # The test box (D132). Sending a masked copy waits for a board member
        # who did not ask (it takes the community's data, masked, off this
        # server); loading one on the test box changes nothing live.
        Guarded(
            Kind.SEND_TEST_COPY,
            "Send a masked copy to test",
            "The server restores the newest backup into a temporary database on this server "
            "(never the live one), replaces every person, address, phone, email and typed "
            "text there with fictional ones, removes uploaded files, payment and bank ids, "
            "service keys, sessions and sign-in factors, keeps amounts, dates, balances, "
            "vote counts and states, and refuses to go on if anything that looks like real "
            "personal data is left. The masked copy is encrypted to the test box's key and "
            "put in the backup bucket under test-copies/; the temporary database is deleted. "
            "The live portal is not changed and stays up.",
            word="SEND",
            production_only=True,
            fresh=False,  # D168: routine
        ),
        Guarded(
            Kind.REFRESH_TEST_COPY,
            "Refresh from production copy",
            "Everything in this test box is replaced by the newest masked copy of production: "
            "every login here ends. This box's own Keys and connections are kept. A one-time "
            "sign-in link for a new test operator sysadmin is emailed to the test inbox. The "
            "portal is unavailable for a few minutes.",
            word="REFRESH",
            approval=False,
            test_only=True,
            fresh=False,  # D168: routine
        ),
        # D178 (owner 2026-12-08): one way, from the POC stage the one-command
        # installer writes to the production stage. A sysadmin with a fresh
        # check; the board is emailed before and after (core.make_production).
        Guarded(
            Kind.MAKE_PRODUCTION,
            "Make this the production site",
            "The pre-launch message hold is switched on first, so nothing reaches the "
            "community. Then the server changes only its own stage settings: the production "
            "stage, no demo data, no testers-only mail, no email redirect, a second board "
            "member for every board seat, no admin or debug pages, and HSTS kept for a year. "
            "The web server and the worker restart with them (about a minute without the "
            "portal); if the portal does not come back, the earlier settings are put back. "
            "There is no way back from the portal.",
            word="PRODUCTION",
            approval=False,
            poc_only=True,
        ),
        Guarded(
            Kind.RESTART_RECORD_CHAIN,
            "Start a new records integrity run",
            "After an update that changed the layout of a kept record table (the "
            "Records integrity card on Health checks says so), the nightly check can "
            "no longer read back the records sealed before it and reports a mismatch. "
            "This starts a new run: every record is sealed afresh as it is now, the next "
            "nightly check starts from it, and "
            "the board and the sysadmins are told, with your reason. Nothing is changed or "
            "repaired; the earlier run's seals and anchors are kept. Use it only for a mismatch "
            "you can explain: a new run nobody expected is a warning sign.",
            word="RESTART",
            reason=True,
        ),
        # D198 (0.90.0, owner): try the next release's combined code on a test
        # system while its full test suite runs. Started only from its own page
        # (core.release_preview, which reads the approval rule
        # server.release_preview); never on the production stage.
        Guarded(
            Kind.INSTALL_PREVIEW,
            "Use a preview of the next release",
            "The server installs the newest preview of the next release that the "
            "coordinator published, in place of the release it runs now, the same way as "
            "an update (a few minutes; the site may be unavailable for a few seconds at "
            "the end). A preview may change before release, and may change the database "
            "the way the release will. Back to the release on System administration installs the "
            "newest release again.",
            approval=False,  # core.release_preview reads its own approval rule
            preview_only=True,
        ),
    )
}

# Pages the guarded tasks start from (URL names).
OWN_PAGE = {
    Kind.RECOVERY_KIT: "recovery_kit",
    Kind.RESTORE_KIT: "recovery_kit_restore",
    Kind.FILES_TO_R2: "file_store",
    Kind.FILES_TO_LOCAL: "file_store",
    Kind.FILES_REMOVE_LOCAL: "file_store",
    Kind.REPAIR_AGENT: "system_repair",
    Kind.REPAIR_HEALTH_TIMER: "system_repair",
    Kind.LIVEPATCH_ON: "keys_connections",
    Kind.LIVEPATCH_OFF: "keys_connections",
    Kind.REBOOT_SERVER: "server_reboot",
    Kind.DR_TEST: "dr_test",
    Kind.BACKUP: "backup_now",
    Kind.SEND_TEST_COPY: "test_copy",
    Kind.REFRESH_TEST_COPY: "test_copy",
    Kind.MAKE_PRODUCTION: "make_production",
    Kind.INSTALL_PREVIEW: "system_preview",
}


def page_for(kind: str) -> str:
    return OWN_PAGE.get(kind, "server_secret")
