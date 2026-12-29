from django.conf import settings
from django.http import Http404
from django.urls import include, path, re_path

from accounts import mfa_views, password_reset, recovery_codes
from audit.views import activity_log, sysadmin_activity
from comms.sends_views import sends_page
from community.profile_views import directory, my_photo, my_profile, prefer_email, profile_photo
from core import (
    activity_views,
    appearance_views,
    demo_mode,
    failed_work_views,
    hub_views,
    jobs_views,
    preview,
    resume_views,
    service_costs_views,
    sysadmin_views,
)
from core import browser_ops_views as ops_views
from core.approval_rules_views import approval_rules_page, server_approval_rules_page
from core.background_views import background_status
from core.board_matrix_views import board_permissions_page
from core.bulk_views import bulk_confirm, bulk_result
from core.decisions_views import decisions_page
from core.error_report_views import error_reports, error_reports_export
from core.followups import set_follow_up
from core.incident_views import incident_detail, incident_list
from core.keys_views import keys_bank_connections, keys_change, keys_connections, keys_service
from core.mode_views import dismiss_notice, explain_terms, set_mode
from core.my_items_views import my_items_page
from core.role_map_views import role_map_page, who_can_do_what
from core.search_views import search_page
from core.security_views import (
    delayed_action,
    security_level_page,
    setup_mode_page,
    setup_mode_reenter,
    sole_board_page,
)
from core.server_task_views import (
    backup_restore,
    backup_schedule,
    demo_data,
    server_tasks,
    server_update_log,
    system_restart,
)
from core.testcopy_views import paused_job_run, test_copy
from core.views import (
    email_limits,
    export_my_data,
    feature_settings,
    healthz,
    home,
    ops_timeline,
    provider_checks_history,
    subject_timeline,
    system_status,
    system_update_review,
)


def not_available(request, *args, **kwargs):
    raise Http404


urlpatterns = [
    path("healthz", healthz, name="healthz"),
    path("background/<int:pk>/", background_status, name="background_status"),
    # D203: bulk actions for low-risk items (core/bulk.py); unregistered keys are 404.
    path("bulk/run/<int:pk>/", bulk_result, name="bulk_result"),
    path("bulk/<str:key>/", bulk_confirm, name="bulk_confirm"),
    path("", home, name="home"),
    path("role-map/", role_map_page, name="role_map"),
    path("who-can-do-what/", who_can_do_what, name="who_can_do_what"),
    # D-SYSADMIN (owner 2026-12-18): the dashboard and its area pages.
    path("ops/", sysadmin_views.sysadmin_home, name="sysadmin_home"),
    path("ops/area/<slug:slug>/", sysadmin_views.sysadmin_area, name="sysadmin_area"),
    # D-SERVICE-COSTS (owner 2026-12-22): what the outside services cost; board and sysadmin.
    path("ops/costs/", service_costs_views.service_costs, name="service_costs"),
    path("ops/status/", system_status, name="system_status"),
    path("ops/update/review/", system_update_review, name="system_update_review"),
    path("ops/status/restart/", system_restart, name="system_restart"),
    # The email usage counter's limits (0.87.0): board or sysadmin, POST only.
    path("ops/status/email-limits/", email_limits, name="email_limits"),
    # Keys and connections (D93): sysadmins; Stripe and SimpleFIN changes also the board.
    path("ops/status/keys/", keys_connections, name="keys_connections"),
    path("ops/status/keys/change/<int:pk>/", keys_change, name="keys_change"),
    # Bank connections (D148): before the service pattern below.
    path(
        "ops/status/keys/bank-connections/",
        keys_bank_connections,
        name="keys_bank_connections",
    ),
    path("ops/status/keys/<slug:service>/", keys_service, name="keys_service"),
    path("ops/tasks/", server_tasks, name="server_tasks"),
    # Restore from a backup (D98): sysadmins, fresh passkey or authenticator, RESTORE typed.
    path("ops/tasks/restore/", backup_restore, name="backup_restore"),
    path("mode/", set_mode, name="ui_mode"),
    # Finish a change kept while the person confirmed it's them (owner 2026-12-02).
    path("confirm/resume/<str:rid>/", resume_views.resume, name="fresh_resume"),
    path("mode/dismiss/", dismiss_notice, name="ui_mode_dismiss"),
    path("ops/tasks/schedule/", backup_schedule, name="backup_schedule"),
    # Show the last update log (0.80.0): the board reads, sysadmins ask the server.
    path("ops/tasks/update-log/", server_update_log, name="server_update_log"),
    # Server set-up from the browser (D136).
    path("ops/tasks/secret/<slug:kind>/", ops_views.server_secret, name="server_secret"),
    path("ops/tasks/request/<int:pk>/", ops_views.host_task_detail, name="host_task_detail"),
    path("ops/tasks/recovery-kit/", ops_views.recovery_kit, name="recovery_kit"),
    path(
        "ops/tasks/recovery-kit/<int:pk>/download/",
        ops_views.recovery_kit_download,
        name="recovery_kit_download",
    ),
    path(
        "ops/tasks/recovery-kit/restore/",
        ops_views.recovery_kit_restore,
        name="recovery_kit_restore",
    ),
    # D-FAILED-WORK: what the portal could not finish by itself.
    # D-JOB-TIMES: every scheduled job, its time, and the restart window.
    path("ops/jobs/", jobs_views.scheduled_jobs, name="scheduled_jobs"),
    path("ops/jobs/restart-window/", jobs_views.restart_window_edit, name="restart_window"),
    path("ops/jobs/autoschedule/", jobs_views.autoschedule, name="autoschedule"),
    path("ops/jobs/<slug:name>/", jobs_views.job_time, name="job_time"),
    path("ops/failed-work/", failed_work_views.failed_work, name="failed_work"),
    # D-EMERGENCY-SHEET: the printed way back in, and whether the paper is still right.
    path("ops/emergency-sheet/", ops_views.emergency_sheet, name="emergency_sheet"),
    path(
        "ops/emergency-sheet/print/",
        ops_views.emergency_sheet_print,
        name="emergency_sheet_print",
    ),
    path(
        "ops/emergency-sheet/where/",
        ops_views.emergency_sheet_lines,
        name="emergency_sheet_lines",
    ),
    path("ops/tasks/file-store/", ops_views.file_store_page, name="file_store"),
    path("ops/status/repair/", ops_views.system_repair, name="system_repair"),
    path("ops/tasks/restart-server/", ops_views.server_reboot, name="server_reboot"),
    # D137: the quarterly disaster recovery test, and Run one now.
    path("ops/tasks/dr-test/", ops_views.dr_test_page, name="dr_test"),
    # 0.52.0: Back up now (the scheduled backup, started by a sysadmin).
    path("ops/tasks/back-up-now/", ops_views.backup_now_page, name="backup_now"),
    # D178: Make this the production site (POC installs only).
    path("ops/tasks/make-production/", ops_views.make_production_page, name="make_production"),
    # D198: Use preview of the next release (off the production stage only).
    path("ops/tasks/preview/", ops_views.preview_page, name="system_preview"),
    # The test box (D132): the masked copy, and paused jobs run by hand.
    path("ops/tasks/test-box/", test_copy, name="test_copy"),
    path("ops/tasks/paused-jobs/", paused_job_run, name="paused_job_run"),
    path("ops/timeline/", ops_timeline, name="ops_timeline"),
    # Error reports (0.82.0): the last week of problems and the support file.
    path("ops/error-reports/", error_reports, name="error_reports"),
    path("ops/error-reports/export/", error_reports_export, name="error_reports_export"),
    # Security level (D111) and initial setup mode (D112).
    path("settings/security/", security_level_page, name="security_level"),
    path(
        "settings/security/notice/<int:pk>/<slug:decision>/",
        delayed_action,
        name="delayed_action",
    ),
    path("settings/setup-mode/", setup_mode_page, name="setup_mode"),
    path("settings/sole-board/", sole_board_page, name="sole_board"),
    # Board permissions (D170): which offices may take each board action.
    path("settings/board-permissions/", board_permissions_page, name="board_permissions"),
    # Approval rules (D181): the board's from Settings, a sysadmin's from Server.
    path("settings/approval-rules/", approval_rules_page, name="approval_rules"),
    path("ops/approval-rules/", server_approval_rules_page, name="server_approval_rules"),
    path("ops/setup-mode/reenter/", setup_mode_reenter, name="setup_mode_reenter"),
    # D107: automated provider tests, their history (sysadmins).
    path("ops/status/providers/", provider_checks_history, name="provider_checks"),
    # D108: incident response records (board and sysadmins; auditor reads).
    path("ops/incidents/", incident_list, name="incidents"),
    path("ops/incidents/<int:pk>/", incident_detail, name="incident_detail"),
    # D110: one history per subject, filtered to what the viewer may see.
    *[
        path(f"history/{kind}/<int:pk>/", subject_timeline, {"kind": kind}, name=f"timeline_{kind}")
        for kind in (
            "lot",
            "account",
            "arc",
            "violation",
            "request",
            "vendor",
            "invoice",
            "election",
        )
    ],
    path("account/profile/", my_profile, name="my_profile"),
    # 0.88.0: the signed-in person's own photo (set or remove), and a photo
    # served after the check (themselves, or the directory when shown).
    path("account/profile/photo/", my_photo, name="my_photo"),
    path("people/<int:pk>/photo/", profile_photo, name="profile_photo"),
    # "Explain finance words" on or off (owner 2026-12-02, D-TERMS): this login only.
    path("account/explain-words/", explain_terms, name="explain_terms"),
    # Color scheme (D182): this login's own mode and palette; a sysadmin's site
    # default; the tab icon in the viewer's scheme.
    path("account/appearance/", appearance_views.appearance_save, name="appearance_save"),
    path("account/units/", appearance_views.units_save, name="units_save"),
    path("system/site-color-scheme/", appearance_views.site_scheme, name="site_scheme"),
    path("scheme-icon.svg", appearance_views.scheme_favicon, name="scheme_favicon"),
    # The short link printed on mailed letters (owner 2026-12-02): a redirect
    # to My profile's official notices choice, after sign-in.
    re_path(r"^email/?$", prefer_email, name="prefer_email"),
    path("account/export/", export_my_data, name="export_my_data"),
    path("directory/", directory, name="directory"),
    path("board/homeowner-view/", preview.start, name="owner_preview_start"),
    path("homeowner-view/exit/", preview.stop, name="owner_preview_stop"),
    path("board/people/<int:pk>/view-as/", preview.start_person, name="person_preview_start"),
    path("board/sysadmin-activity/", sysadmin_activity, name="sysadmin_activity"),
    # 0.109.0 (D-ACTIVITY, D-SENDS): everything the portal did, background tasks
    # too; every email and letter with the outside service's reference.
    path("board/activity-log/", activity_log, name="activity_log"),
    path("board/sends/", sends_page, name="sends"),
    # What happened (owner 2026-12-02): the board-wide activity feed (core/activity.py).
    path("board/activity/", activity_views.board_activity, name="board_activity"),
    path("my-items/", my_items_page, name="my_items"),
    # D134: every decision waiting on a board member, one page.
    path("board/decisions/", decisions_page, name="decisions"),
    path("search/", search_page, name="search"),
    path("board/features/", feature_settings, name="feature_settings"),
    path("board/setup/", hub_views.settings_hub, name="settings_hub"),
    path("ops/demo-data/", demo_data, name="demo_data"),
    path("demo/switch/", demo_mode.switch, name="demo_switch"),
    path("demo/switch-back/", demo_mode.switch_back, name="demo_switch_back"),
    path("community-info/", hub_views.community_info, name="community_info"),
    # Our community (0.81.0, owner 2026-12-06): what is going on, one page.
    path("community/our-community/", hub_views.our_community, name="our_community"),
    # D145: the work sections' overviews.
    path(
        "board/association/",
        hub_views.section_hub,
        {"hub": "association_hub"},
        name="association_hub",
    ),
    path("board/publish/", hub_views.section_hub, {"hub": "publish_hub"}, name="publish_hub"),
    path("board/property/", hub_views.section_hub, {"hub": "property_hub"}, name="property_hub"),
    path("finance/more/", hub_views.finance_more, name="finance_more"),
    re_path(
        r"^follow-up/(?P<kind>violation|collection|work_order)/(?P<pk>[0-9]+)/$",
        set_follow_up,
        name="follow_up_set",
    ),
    # Invite-only, and no self-service change of email address (D5). These
    # come before allauth's own URLs so they win.
    path("accounts/signup/", not_available),
    path("accounts/email/", not_available),
    # The last passkey or app cannot be removed (SEC-004).
    path("accounts/2fa/webauthn/", mfa_views.list_passkeys, name="mfa_list_webauthn"),
    path(
        "accounts/2fa/webauthn/keys/<int:pk>/remove/",
        mfa_views.remove_passkey,
        name="mfa_remove_webauthn",
    ),
    # Review 2026-12-18 M-1: an elevated login confirms its passkey or app
    # before adding or removing one.
    path("accounts/2fa/webauthn/add/", mfa_views.add_passkey, name="mfa_add_webauthn"),
    path("accounts/2fa/totp/activate/", mfa_views.activate_app, name="mfa_activate_totp"),
    path("accounts/2fa/totp/deactivate/", mfa_views.deactivate_app, name="mfa_deactivate_totp"),
    # D58: the reset link still needs the passkey, app or a recovery code.
    re_path(
        r"^accounts/password/reset/key/(?P<uidb36>[0-9A-Za-z]+)-(?P<key>.+)/$",
        password_reset.password_reset_from_key,
        name="account_reset_password_from_key",
    ),
    # D58: recovery codes are shown once, then printed or downloaded from there.
    # Release 0.132.0 review SEC-001: new recovery codes ask an elevated login for its
    # passkey or app, as adding one does.
    path(
        "accounts/2fa/recovery-codes/generate/",
        mfa_views.new_recovery_codes,
        name="mfa_generate_recovery_codes",
    ),
    path(
        "accounts/2fa/recovery-codes/",
        recovery_codes.view_codes,
        name="mfa_view_recovery_codes",
    ),
    path(
        "accounts/2fa/recovery-codes/download/",
        recovery_codes.download_codes,
        name="mfa_download_recovery_codes",
    ),
    path(
        "accounts/2fa/recovery-codes/print/",
        recovery_codes.print_codes,
        name="mfa_print_recovery_codes",
    ),
    path("accounts/", include("allauth.urls")),
    path("", include("accounts.urls")),
    path("", include("community.urls")),
    path("", include("comms.urls")),
    path("", include("operations.urls")),
    path("", include("documents.urls")),
    path("", include("governance.urls")),
    path("", include("arc.urls")),
    path("", include("compliance.urls")),
    path("", include("analytics.urls")),
    path("", include("ledger.urls")),
    path("", include("payments.urls")),
    path("", include("reports.urls")),
]

if settings.ADMIN_ENABLED:
    from django.contrib import admin

    urlpatterns.append(path(settings.ADMIN_URL, admin.site.urls))
