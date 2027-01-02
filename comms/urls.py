from django.urls import path, re_path

from comms import (
    bounce_views,
    bring_views,
    document_send_views,
    inbox_views,
    mailhold_views,
    owner_comms_views,
    papermail_views,
    pwa_views,
    rsvp_views,
    testmail_views,
    text_info_views,
    thread_people_views,
    views,
)

urlpatterns = [
    # The pre-launch message hold (D173): board and staff see it; a board member
    # opens mail to the community, a board member or a sysadmin holds it again.
    path("board/mail-hold/", mailhold_views.mail_hold, name="mail_hold"),
    path("board/mail-hold/open/", mailhold_views.mail_hold_open, name="mail_hold_open"),
    # D178: the held messages' sending, followed by the message hold page.
    path(
        "board/mail-hold/sending/",
        mailhold_views.mail_hold_release_status,
        name="mail_hold_release_status",
    ),
    # Testers (D163): test systems only (404 elsewhere), sysadmins with a
    # fresh second factor. Under /ops/, so refused while demo-switched.
    path("ops/tasks/testers/", testmail_views.testers_page, name="testers"),
    # Add as tester from a person's page (D163 addendum): board, test systems only.
    path(
        "board/people/<int:pk>/tester/",
        testmail_views.person_add_tester,
        name="person_add_tester",
    ),
    # Send an owner-addressed PDF by email or mail (owner 2026-12-04, 0.71.0):
    # POST only, the page's own permission, its scoped queryset (404).
    re_path(
        r"^send/(?P<kind>[a-z_]{3,40})/(?P<key>[0-9]{1,12}(?:-[a-z]{1,12})?)/$",
        document_send_views.document_send,
        name="document_send",
    ),
    # Paper mail (D55): board and manager only.
    path("paper-mail/", papermail_views.paper_mail, name="paper_mail"),
    path("paper-mail/new/", papermail_views.paper_mail_new, name="paper_mail_new"),
    path("paper-mail/combine/", papermail_views.paper_mail_combine, name="paper_mail_combine"),
    path(
        "paper-mail/statements/",
        papermail_views.paper_mail_statements,
        name="paper_mail_statements",
    ),
    # Bounced email (D74): a bounced official notice's paper copy went another way.
    path(
        "paper-mail/bounced/<int:pk>/sent/",
        bounce_views.bounce_paper_done,
        name="bounce_paper_done",
    ),
    path(
        "board/people/<int:pk>/email-bounces/clear/",
        bounce_views.person_email_bounce_clear,
        name="person_email_bounce_clear",
    ),
    path("paper-mail/settings/", papermail_views.paper_mail_settings, name="paper_mail_settings"),
    path("paper-mail/service/prices/", papermail_views.mail_prices_set, name="mail_prices_set"),
    path("paper-mail/service/", papermail_views.print_mail_choice, name="print_mail_choice"),
    path("paper-mail/postgrid-bill/", papermail_views.postgrid_bill, name="postgrid_bill"),
    path("paper-mail/settings/test.pdf", papermail_views.paper_mail_test, name="paper_mail_test"),
    path("paper-mail/<int:pk>/", papermail_views.paper_mail_detail, name="paper_mail_detail"),
    path(
        "paper-mail/<int:pk>/letters.pdf",
        papermail_views.paper_mail_letters,
        name="paper_mail_letters",
    ),
    path(
        "paper-mail/<int:pk>/envelopes.pdf",
        papermail_views.paper_mail_envelopes,
        name="paper_mail_envelopes",
    ),
    path(
        "paper-mail/<int:pk>/labels.pdf",
        papermail_views.paper_mail_labels,
        name="paper_mail_labels",
    ),
    path("paper-mail/<int:pk>/mailed/", papermail_views.paper_mail_mark, name="paper_mail_mark"),
    # Owner notices: one record, one board approval, email and paper
    # (owner 2026-12-07, comms/owner_comms.py). Board and manager.
    path("notices/", owner_comms_views.owner_communications, name="owner_communications"),
    path("notices/<int:pk>/", owner_comms_views.owner_communication, name="owner_communication"),
    path(
        "notices/<int:pk>/letter.pdf",
        owner_comms_views.owner_communication_letter,
        name="owner_communication_letter",
    ),
    path(
        "notices/<int:pk>/approve/",
        owner_comms_views.owner_communication_approve,
        name="owner_communication_approve",
    ),
    path(
        "notices/<int:pk>/withdraw/",
        owner_comms_views.owner_communication_withdraw,
        name="owner_communication_withdraw",
    ),
    path(
        "notices/<int:pk>/cancel/",
        owner_comms_views.owner_communication_cancel,
        name="owner_communication_cancel",
    ),
    # The print-and-mail service (D155): optional feature print_mail_service.
    path("paper-mail/<int:pk>/send/", papermail_views.paper_mail_send, name="paper_mail_send"),
    path(
        "paper-mail/<int:pk>/send/status/",
        papermail_views.paper_mail_send_status,
        name="paper_mail_send_status",
    ),
    path(
        "paper-mail/<int:pk>/service-checked/",
        papermail_views.paper_mail_service_checked,
        name="paper_mail_service_checked",
    ),
    path(
        "paper-mail/<int:pk>/held-mailed/",
        papermail_views.paper_mail_held_mailed,
        name="paper_mail_held_mailed",
    ),
    path(
        "paper-mail/<int:pk>/checked/",
        papermail_views.paper_mail_piece_checked,
        name="paper_mail_piece_checked",
    ),
    # The association inbox (0.70.0 part 3): board, manager, auditor (read),
    # ARC reviewers (the ARC tab). Feature "inbox".
    path("board/inbox/", inbox_views.inbox, name="inbox"),
    path("board/inbox/file-under/", inbox_views.inbox_bulk, name="inbox_bulk"),
    # 0.77.0: the File under type-ahead (a piece of the page; the plain Find still works).
    path("board/inbox/find-items/", inbox_views.inbox_find_items, name="inbox_find_items"),
    path("board/inbox/tags/", inbox_views.inbox_tag_create, name="inbox_tag_create"),
    path("board/inbox/tags/<int:pk>/", inbox_views.inbox_tag_toggle, name="inbox_tag_toggle"),
    path("board/inbox/<int:pk>/retag/", inbox_views.inbox_retag, name="inbox_retag"),
    # Inbox speed (0.74.0): handling it, snooze, reminders, the daily email,
    # filing rules and saved replies (docs/claude/inbox.md).
    path("board/inbox/<int:pk>/claim/", inbox_views.inbox_claim, name="inbox_claim"),
    path("board/inbox/<int:pk>/release/", inbox_views.inbox_release, name="inbox_release"),
    path("board/inbox/<int:pk>/snooze/", inbox_views.inbox_snooze, name="inbox_snooze"),
    path("board/inbox/<int:pk>/unsnooze/", inbox_views.inbox_unsnooze, name="inbox_unsnooze"),
    path("board/inbox/<int:pk>/follow-up/", inbox_views.inbox_follow_up, name="inbox_follow_up"),
    path(
        "board/inbox/<int:pk>/follow-up/<int:action_id>/done/",
        inbox_views.inbox_follow_up_done,
        name="inbox_follow_up_done",
    ),
    path("board/inbox/daily-email/", inbox_views.inbox_digest_choice, name="inbox_digest_choice"),
    path("board/inbox/rules/", inbox_views.inbox_rule_create, name="inbox_rule_create"),
    path("board/inbox/rules/<int:pk>/", inbox_views.inbox_rule_toggle, name="inbox_rule_toggle"),
    path("board/inbox/replies/", inbox_views.inbox_reply_save, name="inbox_reply_save"),
    path(
        "board/inbox/replies/<int:pk>/", inbox_views.inbox_reply_toggle, name="inbox_reply_toggle"
    ),
    path("board/inbox/<int:pk>/", inbox_views.inbox_email, name="inbox_email"),
    path("board/inbox/<int:pk>/add/", inbox_views.inbox_add, name="inbox_add"),
    # 0.86.0 (D185): one's own emailed reply held for one to confirm.
    path(
        "board/inbox/my-reply/<int:pk>/",
        inbox_views.inbox_staff_reply,
        name="inbox_staff_reply",
    ),
    # 0.86.0 (D186): Other email moved to the topic address in its To or Cc.
    path("board/inbox/<int:pk>/move/", inbox_views.inbox_move_topic, name="inbox_move_topic"),
    path("board/inbox/<int:pk>/new/", inbox_views.inbox_new_item, name="inbox_new_item"),
    # D179: an owner's email becomes an owner question in one step.
    path(
        "board/inbox/<int:pk>/to-question/",
        inbox_views.inbox_to_question,
        name="inbox_to_question",
    ),
    # D-EMAIL-DOC: an email's documents, read and opened in their own form.
    path("board/inbox/<int:pk>/read/", inbox_views.inbox_read, name="inbox_read"),
    path("board/inbox/<int:pk>/use/", inbox_views.inbox_use, name="inbox_use"),
    path("board/inbox/<int:pk>/link/", inbox_views.inbox_link, name="inbox_link"),
    path("board/inbox/<int:pk>/file/", inbox_views.inbox_file, name="inbox_file"),
    path("board/inbox/<int:pk>/block/", inbox_views.inbox_block, name="inbox_block"),
    path("board/inbox/<int:pk>/delete/", inbox_views.inbox_delete, name="inbox_delete"),
    path(
        "board/inbox/<int:pk>/files/<int:file_id>/",
        inbox_views.inbox_attachment,
        name="inbox_attachment",
    ),
    re_path(
        r"^board/inbox/addresses/(?P<pk>[0-9]+)/(?P<decision>approve|refuse)/$",
        inbox_views.inbox_address_decide,
        name="inbox_address_decide",
    ),
    path("board/inbox/settings/", inbox_views.inbox_settings_save, name="inbox_settings_save"),
    path("board/inbox/topics/", inbox_views.inbox_topic_add, name="inbox_topic_add"),
    path("board/inbox/topics/<int:pk>/", inbox_views.inbox_topic_toggle, name="inbox_topic_toggle"),
    path(
        "board/inbox/topics/<int:pk>/reading/",
        inbox_views.inbox_topic_reading,
        name="inbox_topic_reading",
    ),
    path("board/inbox/blocked/<int:pk>/", inbox_views.inbox_unblock, name="inbox_unblock"),
    path("board/inbox/purge/", inbox_views.inbox_purge, name="inbox_purge"),
    path(
        "board/inbox/purge/<int:pk>/approve/",
        inbox_views.inbox_purge_decide,
        name="inbox_purge_decide",
    ),
    path(
        "board/people/<int:pk>/communication/",
        inbox_views.person_communication,
        name="person_communication",
    ),
    path("announcements/", views.announcements, name="announcements"),
    path("drafts/<slug:kind>/<int:pk>/delete/", views.draft_delete, name="draft_delete"),
    path("announcements/<int:pk>/", views.announcement_detail, name="announcement_detail"),
    path("announcements/<int:pk>/pdf/", views.announcement_pdf, name="announcement_pdf"),
    path(
        "announcements/<int:pk>/correct/", views.announcement_correct, name="announcement_correct"
    ),
    path(
        "announcements/<int:pk>/take-down/",
        views.announcement_take_down,
        name="announcement_take_down",
    ),
    path(
        "announcements/<int:pk>/dashboard/",
        views.announcement_dashboard,
        name="announcement_dashboard",
    ),
    path("calendar/", views.calendar, name="calendar"),
    path("faq/", views.faq, name="faq"),
    # Installable app (served from the site root so the worker's scope is "/").
    path("manifest.webmanifest", pwa_views.manifest, name="pwa_manifest"),
    path("sw.js", pwa_views.service_worker, name="pwa_service_worker"),
    path("account/push/subscribe/", pwa_views.push_subscribe, name="push_subscribe"),
    path("account/push/unsubscribe/", pwa_views.push_unsubscribe, name="push_unsubscribe"),
    path("account/texts/start/", pwa_views.sms_start, name="sms_start"),
    path("account/texts/verify/", pwa_views.sms_verify, name="sms_verify"),
    path("account/texts/dismiss/", pwa_views.texts_todo_dismiss, name="texts_todo_dismiss"),
    path("account/texts/choices/", pwa_views.sms_choices, name="sms_choices"),
    path("account/texts/contact.vcf", text_info_views.text_contact, name="text_contact"),
    # D-TEXT-CHOICES: no sign-in (fixed words; phone companies read it).
    path("texting/", text_info_views.text_terms, name="text_terms"),
    path("account/texts/stop/", pwa_views.sms_stop, name="sms_stop"),
    path("board/urgent-text/", pwa_views.urgent_notice, name="urgent_notice"),
    path("calendar/<int:pk>/cancel/", views.event_cancel, name="event_cancel"),
    # Event RSVPs and volunteer sign-ups (comms.rsvp)
    path("calendar/<int:pk>/", rsvp_views.event_detail, name="event_detail"),
    path("calendar/<int:pk>/event.ics", views.event_ics, name="event_ics"),
    path("calendar/<int:pk>/rsvp/", rsvp_views.event_rsvp, name="event_rsvp"),
    path(
        "calendar/<int:pk>/rsvp-settings/",
        rsvp_views.event_rsvp_settings,
        name="event_rsvp_settings",
    ),
    path("calendar/<int:pk>/slots/add/", rsvp_views.event_slot_add, name="event_slot_add"),
    re_path(
        r"^calendar/slots/(?P<pk>[0-9]+)/(?P<action>join|leave|remove)/$",
        rsvp_views.event_slot_action,
        name="event_slot_action",
    ),
    path("calendar/<int:pk>/rsvps.csv", rsvp_views.event_rsvp_export, name="event_rsvp_export"),
    path(
        "calendar/<int:pk>/head-count.pdf",
        rsvp_views.event_headcount_pdf,
        name="event_headcount_pdf",
    ),
    path("calendar/<int:pk>/bring-list.pdf", bring_views.event_bring_pdf, name="event_bring_pdf"),
    # Bring lists on Social events (0.72.0)
    path("calendar/<int:pk>/bring/", bring_views.event_bring_add, name="event_bring_add"),
    path("calendar/<int:pk>/bring/ask/", bring_views.event_bring_assign, name="event_bring_assign"),
    path("calendar/<int:pk>/wants/", bring_views.event_want_add, name="event_want_add"),
    path(
        "calendar/wants/<int:pk>/signup/",
        bring_views.event_want_signup,
        name="event_want_signup",
    ),
    path(
        "calendar/wants/<int:pk>/<str:action>/",
        bring_views.event_want_action,
        name="event_want_action",
    ),
    path(
        "calendar/bring/<int:pk>/<str:action>/",
        bring_views.event_bring_action,
        name="event_bring_action",
    ),
    re_path(
        r"^threads/(?P<kind>request|arc|violation|work_order|committee_topic|committee_mail)/(?P<pk>[0-9]+)/post/$",
        views.thread_post,
        name="thread_post",
    ),
    # Association inbox (0.70.0): "Confirm and add to the thread" for an
    # emailed reply held because the mail server could not confirm the sender.
    re_path(
        r"^threads/(?P<kind>request|arc|violation|work_order)/(?P<pk>[0-9]+)/email/"
        r"(?P<email_id>[0-9]+)/confirm/$",
        views.thread_email_confirm,
        name="thread_email_confirm",
    ),
    # Replies to several people and Anonymous mode (0.73.0, D-MULTI-REPLY).
    re_path(
        r"^threads/(?P<kind>request|arc|violation|work_order)/(?P<pk>[0-9]+)/reply-many/$",
        thread_people_views.thread_reply_many,
        name="thread_reply_many",
    ),
    re_path(
        r"^threads/(?P<kind>request|arc|violation|work_order)/(?P<pk>[0-9]+)/people/"
        r"(?P<participant_id>[0-9]+)/end/$",
        thread_people_views.thread_participant_end,
        name="thread_participant_end",
    ),
    re_path(
        r"^threads/(?P<kind>request|arc|violation|work_order)/(?P<pk>[0-9]+)/outside/"
        r"(?P<code_id>[0-9]+)/revoke/$",
        thread_people_views.thread_outside_revoke,
        name="thread_outside_revoke",
    ),
    re_path(
        r"^threads/(?P<kind>request|arc|violation|work_order)/(?P<pk>[0-9]+)/messages/"
        r"(?P<message_id>[0-9]+)/discard/$",
        thread_people_views.thread_discard,
        name="thread_discard",
    ),
    re_path(
        r"^threads/(?P<kind>request|arc|violation|work_order)/(?P<pk>[0-9]+)/anonymous/$",
        thread_people_views.thread_anonymous,
        name="thread_anonymous",
    ),
    re_path(
        r"^conversations/(?P<kind>request|arc|violation|work_order)/(?P<pk>[0-9]+)/$",
        thread_people_views.thread_conversation,
        name="thread_conversation",
    ),
]
