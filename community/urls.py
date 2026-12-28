from django.urls import path, re_path
from django.views.generic import RedirectView

from community import (
    account_views,
    assistant_views,
    branding_views,
    clarity_views,
    config_views,
    guide_views,
    help_views,
    home_picker_views,
    lot_map_views,
    merge_views,
    name_views,
    owner_setup_views,
    privacy_views,
    profile_views,
    register_views,
    reservation_views,
    retention_views,
    rules_workbook_views,
    scantext_views,
    setup_views,
    transfer_views,
    vendor_review_views,
    views,
    weather_views,
)

urlpatterns = [
    # Community vendor reviews (D140, optional feature "vendor_reviews").
    path("community/vendor-reviews/", vendor_review_views.vendor_reviews, name="vendor_reviews"),
    path(
        "community/vendor-reviews/suggest/",
        vendor_review_views.vendor_review_suggest,
        name="vendor_review_suggest",
    ),
    path(
        "community/vendor-reviews/new/",
        vendor_review_views.vendor_review_write,
        name="vendor_review_write",
    ),
    path(
        "community/vendor-reviews/mine/",
        vendor_review_views.vendor_review_mine,
        name="vendor_review_mine",
    ),
    path(
        "community/vendor-reviews/vendor/<int:pk>/",
        vendor_review_views.vendor_review_vendor,
        name="vendor_review_vendor",
    ),
    path(
        "community/vendor-reviews/review/<int:pk>/edit/",
        vendor_review_views.vendor_review_edit,
        name="vendor_review_edit",
    ),
    path(
        "community/vendor-reviews/review/<int:pk>/report/",
        vendor_review_views.vendor_review_report,
        name="vendor_review_report",
    ),
    path(
        "community/vendor-reviews/photo/<int:pk>/",
        vendor_review_views.vendor_review_photo,
        name="vendor_review_photo",
    ),
    path(
        "community/vendor-reviews/review/<int:pk>/photos/",
        vendor_review_views.vendor_review_photo_add,
        name="vendor_review_photo_add",
    ),
    path(
        "community/vendor-reviews/photo/<int:pk>/remove/",
        vendor_review_views.vendor_review_photo_remove,
        name="vendor_review_photo_remove",
    ),
    re_path(
        r"^board/vendor-reviews/photo/(?P<pk>[0-9]+)/(?P<action>approve|decline)/$",
        vendor_review_views.vendor_review_photo_decide,
        name="vendor_review_photo_decide",
    ),
    re_path(
        r"^community/vendor-reviews/review/(?P<pk>[0-9]+)/(?P<action>withdraw)/$",
        vendor_review_views.vendor_review_action,
        name="vendor_review_action",
    ),
    path(
        "board/vendor-reviews/moderation/",
        vendor_review_views.vendor_review_moderation,
        name="vendor_review_moderation",
    ),
    re_path(
        r"^board/vendor-reviews/review/(?P<pk>[0-9]+)/(?P<action>approve|decline|keep|hide)/$",
        vendor_review_views.vendor_review_decide,
        name="vendor_review_decide",
    ),
    path(
        "board/vendor-reviews/merge/",
        vendor_review_views.vendor_review_merge,
        name="vendor_review_merge",
    ),
    path(
        "board/vendor-reviews/merge/<int:pk>/undo/",
        vendor_review_views.vendor_review_merge_undo,
        name="vendor_review_merge_undo",
    ),
    path(
        "board/vendor-reviews/vendor/<int:pk>/edit/",
        vendor_review_views.vendor_review_vendor_edit,
        name="vendor_review_vendor_edit",
    ),
    path(
        "board/vendor-reviews/trades/",
        vendor_review_views.vendor_review_trade,
        name="vendor_review_trade",
    ),
    # The home picker's type-ahead (D96): any signed-in portal user.
    path("homes/suggest/", home_picker_views.home_suggest, name="home_suggest"),
    # Community setup wizard (D51)
    path("board/community-setup/", setup_views.setup_home, name="setup_home"),
    path("board/community-setup/start/", setup_views.setup_start, name="setup_start"),
    # D-CONFIG: start from an exported configuration (a blank install only),
    # and Settings -> Export configuration.
    path("board/community-setup/import/", config_views.setup_import, name="setup_import"),
    path("settings/export-configuration/", config_views.config_export, name="config_export"),
    # D-COMPARE: what is set differently on two portals (live and test).
    path("settings/compare-portals/", config_views.config_compare, name="config_compare"),
    # B1 (owner 2026-12-12): every setting still needing a value or citation.
    path("board/community-setup/needs-attention/", setup_views.setup_needs, name="setup_needs"),
    path("board/community-setup/<slug:step>/", setup_views.setup_step, name="setup_step"),
    # Scanned governing documents read twice and checked by the board (D-SCAN-TEXT).
    path(
        "board/community-setup/documents/scans/<int:pk>/",
        scantext_views.scan_check,
        name="setup_scan_check",
    ),
    path(
        "board/community-setup/documents/scans/line/<int:pk>/",
        scantext_views.scan_check_line,
        name="setup_scan_check_line",
    ),
    path(
        "board/community-setup/documents/scans/page/<int:pk>/picture/",
        scantext_views.scan_page_picture,
        name="setup_scan_page_picture",
    ),
    path(
        "board/community-setup/documents/<int:pk>/read-scan/",
        scantext_views.scan_read_again,
        name="setup_scan_read_again",
    ),
    path("board/branding/", branding_views.branding_settings, name="branding_settings"),
    path("board/clarity/", clarity_views.clarity_settings, name="clarity_settings"),
    # The lot map on the Neighbor directory (owner 2026-12-10): street names.
    path("board/lot-map/", lot_map_views.lot_map_settings, name="lot_map_settings"),
    path("branding/logo/", branding_views.branding_logo, name="branding_logo"),
    path("branding/icon-<int:size>.png", branding_views.branding_icon, name="branding_icon"),
    path(
        "branding/login-background/<int:pk>.jpg",
        branding_views.login_background_image,
        name="login_background_image",
    ),
    path(
        "branding/login-background/<int:pk>-<int:width>.<str:fmt>",
        branding_views.login_background_rendition,
        name="login_background_rendition",
    ),
    path("my-home/", views.my_lot, name="my_lot"),
    re_path(
        r"^board/seat-proposals/(?P<pk>[0-9]+)/(?P<decision>approve|decline)/$",
        views.seat_nomination_decide,
        name="seat_nomination_decide",
    ),
    path("board/roster/", views.roster, name="roster"),
    path("my-lot/", RedirectView.as_view(pattern_name="my_lot", permanent=False)),
    path("my-history/", account_views.my_history, name="my_history"),
    path(
        "my-history/<int:index>/statement.pdf",
        account_views.my_history_statement_pdf,
        name="my_history_statement_pdf",
    ),
    path(
        "my-home/accounts/<int:pk>/change/",
        account_views.account_change_request,
        name="account_change_request",
    ),
    path(
        "my-home/changes/<int:pk>/deed/<int:file_id>/",
        account_views.account_change_deed,
        name="account_change_deed",
    ),
    path(
        "my-home/changes/<int:pk>/withdraw/",
        account_views.account_change_withdraw,
        name="account_change_withdraw",
    ),
    re_path(
        r"^board/account-changes/(?P<pk>[0-9]+)/(?P<decision>approve|decline)/$",
        account_views.account_change_decide,
        name="account_change_decide",
    ),
    path("account/contacts/add/", account_views.contact_method_add, name="contact_method_add"),
    path(
        "account/contacts/<int:pk>/notices/",
        account_views.contact_method_notices,
        name="contact_method_notices",
    ),
    path("account/notices/", profile_views.notice_choice, name="notice_choice"),
    path(
        "account/contacts/<int:pk>/remove/",
        account_views.contact_method_remove,
        name="contact_method_remove",
    ),
    path(
        "board/accounts/<int:pk>/number/", account_views.account_number, name="lot_account_number"
    ),
    path(
        "board/accounts/<int:pk>/people/add/",
        account_views.account_contact_add,
        name="lot_account_contact_add",
    ),
    path(
        "board/account-people/<int:pk>/end/",
        account_views.account_contact_end,
        name="lot_account_contact_end",
    ),
    path(
        "community/board-and-committees/",
        views.board_and_committees,
        name="board_and_committees",
    ),
    # Owner help (D73)
    path("help/", help_views.help_index, name="help"),
    path("help/ask/", help_views.ask_board, name="ask_board"),
    path("help/assistant/", assistant_views.assistant_page, name="assistant"),
    path("help/assistant/ask/", assistant_views.assistant_ask, name="assistant_ask"),
    path("help/assistant/about/", assistant_views.about_acorn, name="about_acorn"),
    path("account/helper/", assistant_views.helper_save, name="helper_save"),
    path(
        "help/assistant/<int:pk>/feedback/",
        assistant_views.assistant_feedback,
        name="assistant_feedback",
    ),
    path("help/assistant/asked/", assistant_views.assistant_asked, name="assistant_asked"),
    path("ops/helper/", assistant_views.helper_insights, name="helper_insights"),
    path(
        "ops/helper/answer/",
        assistant_views.helper_insights_answer,
        name="helper_insights_answer",
    ),
    path(
        "help/assistant/send/<int:pk>/",
        assistant_views.assistant_send,
        name="assistant_send",
    ),
    path(
        "help/assistant/words/<int:pk>/",
        assistant_views.assistant_synonym,
        name="assistant_synonym",
    ),
    path("help/getting-started/", help_views.getting_started, name="getting_started"),
    # One step per screen (owner, 2026-11-30).
    path(
        "help/getting-started/steps/", help_views.getting_started_flow, name="getting_started_flow"
    ),
    path(
        "help/getting-started/steps/<slug:key>/",
        help_views.getting_started_step,
        name="getting_started_step",
    ),
    path(
        "help/getting-started/steps/<slug:key>/go/",
        help_views.getting_started_go,
        name="getting_started_go",
    ),
    # Illustrated guides by role (owner 2026-12-12), before the topic pages' catch-all.
    path("help/guides/", help_views.guides_index, name="guides"),
    path("help/guides/<slug:slug>/", help_views.guide, name="guide"),
    path(
        "help/guides/<slug:slug>/pictures/<slug:name>.png",
        help_views.guide_picture,
        name="guide_picture",
    ),
    # One how-to on its own page: where Search opens it.
    path("help/how-to/<slug:key>/", help_views.howto, name="howto"),
    # The Community guide (D-COMMUNITY-GUIDE): before help/<slug>/.
    path("help/community/", guide_views.community_guide, name="community_guide"),
    path(
        "help/community/manage/",
        guide_views.community_guide_manage,
        name="community_guide_manage",
    ),
    path(
        "help/community/manage/topic/<slug:key>/",
        guide_views.community_guide_edit,
        name="community_guide_edit",
    ),
    path(
        "help/community/manage/answer/",
        guide_views.community_guide_answer,
        name="community_guide_answer",
    ),
    path(
        "help/community/manage/answer/<slug:key>/",
        guide_views.community_guide_answer,
        name="community_guide_answer",
    ),
    path(
        "help/community/manage/import/",
        guide_views.community_guide_import,
        name="community_guide_import",
    ),
    # D-WEATHER-WIDGET: before help/<slug>/.
    path("weather/", weather_views.weather_page, name="weather_page"),
    path("weather/radar.webp", weather_views.weather_radar, name="weather_radar"),
    path("help/weather/", weather_views.weather_help, name="weather_help"),
    path(
        "help/community/manage/export/",
        guide_views.community_guide_export,
        name="community_guide_export",
    ),
    # D-PRIVACY-POLICY: the public policy; a board member edits it.
    path("privacy/", privacy_views.privacy_page, name="privacy_policy"),
    path("privacy/edit/", privacy_views.privacy_edit, name="privacy_policy_edit"),
    path("help/<slug:slug>/", help_views.help_topic, name="help_topic"),
    path("help/<slug:slug>/text/", help_views.help_text_save, name="help_text_save"),
    path("welcome/", help_views.welcome, name="welcome"),
    # The owner setup wizard (D-OWNER-SETUP, owner 2026-12-19): full screen, skippable.
    path("welcome/setup/", owner_setup_views.owner_setup, name="owner_setup"),
    path("welcome/setup/try/", owner_setup_views.owner_setup_try, name="owner_setup_try"),
    path("welcome/setup/<slug:step>/", owner_setup_views.owner_setup_step, name="owner_setup_step"),
    path("help/acorn/welcome/hide/", help_views.acorn_welcome_hide, name="acorn_welcome_hide"),
    path("lots/", views.lot_list, name="lot_list"),
    # Import homes and owners (D54): board only.
    path("lots/import/", register_views.register_import, name="register_import"),
    re_path(
        r"^lots/import/current\.(?P<fmt>csv|xlsx)$",
        register_views.register_export,
        name="register_export",
    ),
    re_path(
        r"^lots/import/template\.(?P<fmt>csv|xlsx)$",
        register_views.register_template,
        name="register_template",
    ),
    path(
        "lots/import/<int:pk>/",
        register_views.register_import_detail,
        name="register_import_detail",
    ),
    path(
        "lots/import/<int:pk>/import/",
        register_views.register_import_run,
        name="register_import_run",
    ),
    path(
        "lots/import/<int:pk>/check-again/",
        register_views.register_import_rescan,
        name="register_import_rescan",
    ),
    path(
        "lots/import/<int:pk>/delete-file/",
        register_views.register_import_remove,
        name="register_import_remove",
    ),
    path(
        "lots/import/<int:pk>/file/",
        register_views.register_import_file,
        name="register_import_file",
    ),
    path("lots/<int:pk>/", views.lot_detail, name="lot_detail"),
    path("lots/<int:pk>/transfer/", views.lot_transfer, name="lot_transfer"),
    # Transfer to new owner (owner 2026-12-01): the guided steps.
    path(
        "lots/<int:pk>/transfer/sale/", transfer_views.lot_transfer_sale, name="lot_transfer_sale"
    ),
    path(
        "lots/<int:pk>/transfer/owners/",
        transfer_views.lot_transfer_owners,
        name="lot_transfer_owners",
    ),
    path(
        "lots/<int:pk>/transfer/review/",
        transfer_views.lot_transfer_review,
        name="lot_transfer_review",
    ),
    path(
        "lots/<int:pk>/transfer/done/", transfer_views.lot_transfer_done, name="lot_transfer_done"
    ),
    path("lots/<int:pk>/transfer/change/", transfer_views.lot_sale_change, name="lot_sale_change"),
    path(
        "lots/<int:pk>/transfer/statement.pdf",
        transfer_views.lot_transfer_statement,
        name="lot_transfer_statement",
    ),
    path(
        "lots/<int:pk>/transfer/forward/<int:person_id>/",
        transfer_views.lot_transfer_forward,
        name="lot_transfer_forward",
    ),
    path("board/", views.board_home, name="board_home"),
    path("board/community/", views.community_settings, name="community_settings"),
    path("board/community/rules/", views.community_rule_save, name="community_rule_save"),
    path("board/community/workbook/", rules_workbook_views.rules_workbook, name="rules_workbook"),
    path(
        "board/community/workbook/download/",
        rules_workbook_views.rules_workbook_download,
        name="rules_workbook_download",
    ),
    path(
        "board/community/workbook/apply/",
        rules_workbook_views.rules_workbook_apply,
        name="rules_workbook_apply",
    ),
    path(
        "board/community/dues-schedule/<int:pk>/cancel/",
        views.dues_schedule_cancel,
        name="dues_schedule_cancel",
    ),
    path("board/community/profile/", views.community_profile_save, name="community_profile_save"),
    path("board/community/areas/", views.common_area_save, name="common_area_save"),
    path("board/approvals/", views.approvals, name="approvals"),
    path("board/people/", views.people, name="people"),
    path("board/people/<int:pk>/", views.person_detail, name="person_detail"),
    path("board/people/<int:pk>/name/", name_views.person_name_change, name="person_name_change"),
    # Merge duplicate people (D-MERGE, owner 2026-12-02).
    path("board/people/<int:pk>/merge/", merge_views.person_merge, name="person_merge"),
    path(
        "board/people/<int:pk>/merge/confirm/",
        merge_views.person_merge_confirm,
        name="person_merge_confirm",
    ),
    path("board/people/<int:pk>/merged/", merge_views.person_merged, name="person_merged"),
    path(
        "board/people/merge-proposals/<int:pk>/",
        merge_views.person_merge_proposal,
        name="person_merge_proposal",
    ),
    path(
        "board/people/merge-proposals/<int:pk>/decide/",
        merge_views.person_merge_decide,
        name="person_merge_decide",
    ),
    path("board/people/merges/<int:pk>/undo/", merge_views.person_unmerge, name="person_unmerge"),
    path("account/profile/name/", name_views.my_name_change, name="my_name_change"),
    path(
        "board/people/<int:pk>/ownerships/", views.person_add_ownership, name="person_add_ownership"
    ),
    path("board/people/<int:pk>/seats/", views.person_add_seat, name="person_add_seat"),
    path("board/people/<int:pk>/offices/", views.person_add_office, name="person_add_office"),
    path("board/people/<int:pk>/roles/", views.person_add_role, name="person_add_role"),
    path("board/people/<int:pk>/email/", views.person_email, name="person_email"),
    path("board/people/<int:pk>/delivery/", views.person_delivery, name="person_delivery"),
    path(
        "board/people/delivery-requests/<int:pk>/decide/",
        views.person_delivery_decide,
        name="person_delivery_decide",
    ),
    path(
        "board/people/<int:pk>/mailing-address/",
        views.person_mailing_address,
        name="person_mailing_address",
    ),
    path(
        "board/people/<int:pk>/nominate-sysadmin/",
        views.sysadmin_nominate,
        name="sysadmin_nominate",
    ),
    path("board/ownerships/<int:pk>/end/", views.ownership_end, name="ownership_end"),
    path("board/seats/<int:pk>/end/", views.seat_end, name="seat_end"),
    path("board/offices/<int:pk>/end/", views.office_end, name="office_end"),
    path("board/roles/<int:pk>/end/", views.role_end, name="role_end"),
    re_path(
        r"^board/nominations/(?P<pk>[0-9]+)/(?P<decision>approve|decline)/$",
        views.nomination_decide,
        name="nomination_decide",
    ),
    # Common-area reservations (optional feature "reservations")
    path("reservations/", reservation_views.reservations_page, name="reservations"),
    path("reservations/<int:pk>/", reservation_views.reservation_detail, name="reservation_detail"),
    re_path(
        r"^reservations/(?P<pk>[0-9]+)/(?P<action>approve|decline|cancel|keep)/$",
        reservation_views.reservation_action,
        name="reservation_action",
    ),
    path(
        "board/reservations/", reservation_views.reservation_settings, name="reservation_settings"
    ),
    path(
        "board/reservations/areas/<int:pk>/",
        reservation_views.reservation_area_save,
        name="reservation_area_save",
    ),
    # Retention of former owners' contact details
    path("board/retention/", retention_views.retention, name="retention"),
    path("board/retention/run/", retention_views.retention_run, name="retention_run"),
]
