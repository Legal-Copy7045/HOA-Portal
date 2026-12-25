from django.urls import path, re_path

from governance import agenda_views as av
from governance import amendment_paper_views as apv
from governance import amendment_views as amv
from governance import committee_views as cv
from governance import election_views as ev
from governance import letter_views as lv
from governance import live_views as lmv
from governance import opcal_views as ocv
from governance import packet_views as pv
from governance import social_views as socv
from governance import statute_views as stv
from governance import survey_views as sv
from governance import views
from governance import vote_document_views as vdv
from governance import voting_views as vv

urlpatterns = [
    # Board agenda (D124)
    path("board/agenda/", av.board_agenda, name="board_agenda"),
    # 0.94.0: the base operational calendar (board and manager read, board confirms).
    path("board/base-calendar/", ocv.base_calendar, name="base_calendar"),
    path("board/agenda/decisions/", av.decisions_waiting, name="agenda_decisions"),
    path("board/agenda/draft-motion/", av.agenda_draft_motion, name="agenda_draft_motion"),
    path("board/agenda/<int:pk>/", av.agenda_item, name="agenda_item"),
    path("board/agenda/<int:pk>/sign/", av.agenda_sign, name="agenda_sign"),
    # D-VOTE-RECORD (owner 2026-12-22): the decision's PDF record, made on
    # its first download and kept.
    path("board/agenda/<int:pk>/vote-record/", av.agenda_vote_record, name="agenda_vote_record"),
    path(
        "board/agenda/from/<slug:key>/<int:pk>/",
        av.put_source_on_agenda,
        name="agenda_source_put",
    ),
    path("meetings/<int:pk>/agenda/", av.meeting_agenda, name="meeting_agenda"),
    path("meetings/archive/", av.meetings_archive, name="meetings_archive"),
    path(
        "meetings/archive/<int:pk>/", av.meetings_archive_meeting, name="meetings_archive_meeting"
    ),
    path("meetings/archive/resolutions/", av.resolutions_index, name="archive_resolutions"),
    path("topics/", av.my_topic_requests, name="my_topic_requests"),
    path("topics/<int:pk>/withdraw/", av.topic_request_withdraw, name="topic_request_withdraw"),
    path("topics/<int:pk>/files/<int:file_id>/", av.topic_request_file, name="topic_request_file"),
    path("committees/", cv.committee_list, name="committees"),
    # 0.78.0 (owner 2026-12-05): My committees (members) and the board's setup.
    path("committees/mine/", cv.my_committees, name="my_committees"),
    path("board/committees/", cv.committees_manage, name="committees_manage"),
    path("board/committees/<int:pk>/", cv.committee_manage, name="committee_manage"),
    path("committees/<int:pk>/", cv.committee_detail, name="committee_detail"),
    re_path(
        r"^committees/(?P<pk>[0-9]+)/do/(?P<action>appoint|retire|reactivate|topic|task|event)/$",
        cv.committee_action,
        name="committee_action",
    ),
    path(
        "committees/<int:pk>/tasks/<int:task_id>/close/",
        cv.committee_task_close,
        name="committee_task_close",
    ),
    path("committees/topics/<int:pk>/", cv.committee_topic_detail, name="committee_topic_detail"),
    # The social committee (owner 2026-12-04, 0.72.0)
    path(
        "committees/<int:pk>/settings/",
        socv.committee_settings_save,
        name="committee_settings_save",
    ),
    path(
        "committees/<int:pk>/sender-name/",
        socv.committee_sender_propose,
        name="committee_sender_propose",
    ),
    path(
        "committees/sender-names/<int:pk>/<str:decision>/",
        socv.committee_sender_decide,
        name="committee_sender_decide",
    ),
    path("committees/<int:pk>/spending/", socv.committee_spending, name="committee_spending"),
    path("committees/<int:pk>/inbox/", socv.committee_inbox, name="committee_inbox"),
    path(
        "committees/<int:pk>/write/",
        socv.committee_conversation_start,
        name="committee_conversation_start",
    ),
    path("committees/mail/<int:pk>/", socv.committee_conversation, name="committee_conversation"),
    path("committees/<int:pk>/events/new/", socv.social_event_new, name="social_event_new"),
    path(
        "committees/<int:pk>/committee-events/new/",
        socv.committee_event_new,
        name="committee_event_new",
    ),
    path(
        "committee-events/<int:pk>/edit/",
        socv.committee_event_edit,
        name="committee_event_edit",
    ),
    path("committees/events/<int:pk>/edit/", socv.social_event_edit, name="social_event_edit"),
    path(
        "committees/events/<int:pk>/cancel/", socv.social_event_cancel, name="social_event_cancel"
    ),
    path(
        "committees/events/<int:pk>/announce/",
        socv.social_event_announce,
        name="social_event_announce",
    ),
    path(
        "board/committee-members/<int:pk>/end/",
        cv.committee_member_end,
        name="committee_member_end",
    ),
    path("elections/", vv.elections, name="elections"),
    path("elections/<int:pk>/", ev.election_detail, name="election_detail"),
    path(
        "elections/<int:pk>/who-voted.csv",
        ev.election_who_voted_csv,
        name="election_who_voted_csv",
    ),
    re_path(
        r"^elections/(?P<pk>[0-9]+)/do/(?P<action>[a-z]+)/$",
        ev.election_action,
        name="election_action",
    ),
    path("meetings/<int:pk>/proxy/", ev.proxy_grant, name="proxy_grant"),
    path("proxies/<int:pk>/revoke/", ev.proxy_revoke, name="proxy_revoke"),
    path("board/consents/", ev.consents, name="consents"),
    path("board/consents/<int:pk>/", ev.consent_detail, name="consent_detail"),
    path("meetings/", views.meetings, name="meetings"),
    path("meetings/<int:pk>/", views.meeting_detail, name="meeting_detail"),
    path("meetings/<int:pk>/recording/", stv.meeting_recording_add, name="meeting_recording_add"),
    path("meetings/<int:pk>/no-quorum/", stv.meeting_no_quorum, name="meeting_no_quorum"),
    path("meetings/<int:pk>/meeting.ics", views.meeting_ics, name="meeting_ics"),
    re_path(
        r"^meetings/(?P<pk>[0-9]+)/(?P<action>notice|held|cancelled|minutes|approve_minutes)/$",
        views.meeting_action,
        name="meeting_action",
    ),
    # The guided meeting (0.71.0 part C, D-LIVE).
    path("meetings/<int:pk>/live/", lmv.meeting_live, name="meeting_live"),
    re_path(
        r"^meetings/(?P<pk>[0-9]+)/live/(?P<action>[a-z_]+)/$",
        lmv.meeting_live_action,
        name="meeting_live_action",
    ),
    # Bring forward an item from the floor (owner 2026-12-12, D-FORWARD).
    path("meetings/<int:pk>/bring-forward/", lmv.meeting_live_forward, name="meeting_live_forward"),
    path("meetings/<int:pk>/watch/", lmv.meeting_live_status, name="meeting_live_status"),
    path("meetings/<int:pk>/present/", lmv.meeting_present, name="meeting_present"),
    path("meetings/phone-votes/", lmv.phone_votes, name="phone_votes"),
    # Word a topic as a motion with the AI (owner 2026-12-20).
    path("meetings/word-motion/", lmv.word_motion, name="word_motion"),
    # 0.90.0 (D195, D196): QR check-in, the minutes' review, action items.
    path("meetings/<int:pk>/here/<str:code>/", lmv.meeting_here, name="meeting_here"),
    path("meetings/<int:pk>/check-in/", lmv.meeting_checkin, name="meeting_checkin"),
    path("meetings/<int:pk>/leave/", lmv.meeting_leave, name="meeting_leave"),
    path("meetings/<int:pk>/join/", lmv.meeting_join, name="meeting_join"),
    re_path(
        r"^meetings/(?P<pk>[0-9]+)/attendance-log/(?P<fmt>pdf|csv)/$",
        lmv.meeting_attendance_log,
        name="meeting_attendance_log",
    ),
    re_path(
        r"^meetings/(?P<pk>[0-9]+)/check-in/(?P<action>code_on|code_off|walk_in|not_present|left)/$",
        lmv.meeting_checkin_action,
        name="meeting_checkin_action",
    ),
    path("meetings/<int:pk>/minutes/review/", lmv.live_minutes, name="live_minutes"),
    path(
        "meetings/<int:pk>/minutes/certified/",
        lmv.certified_minutes,
        name="certified_minutes",
    ),
    path(
        "meetings/<int:pk>/minutes/certified/file/",
        lmv.certified_minutes_file,
        name="certified_minutes_file",
    ),
    path("meetings/action-items/<int:pk>/", lmv.action_item, name="action_item"),
    path("meetings/<int:pk>/packet/", pv.meeting_packet, name="meeting_packet"),
    path(
        "meetings/<int:pk>/packets/<int:packet_id>/zip/",
        pv.meeting_packet_zip,
        name="meeting_packet_zip",
    ),
    # The Annual Board Letter (D128): board pages only.
    path("board/presidents-letter/", lv.presidents_letters, name="presidents_letters"),
    path("board/presidents-letter/<int:pk>/", lv.presidents_letter, name="presidents_letter"),
    re_path(
        r"^board/presidents-letter/(?P<pk>[0-9]+)/do/(?P<action>[a-z_]+)/$",
        lv.presidents_letter_action,
        name="presidents_letter_action",
    ),
    path(
        "board/presidents-letter/<int:pk>/sign/",
        lv.presidents_letter_sign,
        name="presidents_letter_sign",
    ),
    path(
        "board/presidents-letter/<int:pk>/letter.pdf",
        lv.presidents_letter_pdf,
        name="presidents_letter_pdf",
    ),
    path("resolutions/", views.resolutions, name="resolutions"),
    path("resolutions/read-all/", views.resolutions_mark_all_read, name="resolutions_read_all"),
    path("resolutions/<int:pk>/read/", views.resolution_mark_read, name="resolution_read"),
    path("resolutions/<int:pk>/open/", views.resolution_open, name="resolution_open"),
    path("records-requests/", views.records_requests, name="records_requests"),
    path("records-requests/<int:pk>/", views.records_request_detail, name="records_request_detail"),
    path(
        "records-requests/<int:pk>/share/",
        views.records_request_share,
        name="records_request_share",
    ),
    re_path(
        r"^records-requests/(?P<pk>[0-9]+)/(?P<action>[a-z_]+)/$",
        views.records_request_action,
        name="records_request_action",
    ),
    path("voting/", vv.voting, name="voting"),
    path("voting/manage/", vv.voting_manage, name="voting_manage"),
    path("surveys/", vv.surveys_list, name="surveys"),
    path("surveys/<int:pk>/", sv.survey_detail, name="survey_detail"),
    path(
        "committees/<int:pk>/surveys/new/",
        sv.committee_survey_create,
        name="committee_survey_create",
    ),
    path("surveys/<int:pk>/results/", sv.survey_results, name="survey_results"),
    path("surveys/<int:pk>/export/", sv.survey_export, name="survey_export"),
    re_path(
        r"^surveys/(?P<pk>[0-9]+)/do/(?P<action>settings|question|open|close|share|unshare)/$",
        sv.survey_action,
        name="survey_action",
    ),
    re_path(
        r"^surveys/questions/(?P<pk>[0-9]+)/(?P<action>edit|up|down|remove)/$",
        sv.survey_question_action,
        name="survey_question_action",
    ),
    path("votes/", vv.votes, name="votes"),
    # Amendment ballots (owner 2026-12-18): one question per proposed amendment.
    path("votes/amendments/new/", amv.amendment_new, name="amendment_new"),
    path("votes/amendments/<int:pk>/", amv.amendment_ballot, name="amendment_ballot"),
    path("votes/amendments/<int:pk>/booklet/", amv.amendment_booklet, name="amendment_booklet"),
    path(
        "votes/amendments/<int:pk>/edit/", amv.amendment_ballot_edit, name="amendment_ballot_edit"
    ),
    path("votes/amendments/<int:pk>/sections/", amv.amendment_sections, name="amendment_sections"),
    path("votes/amendments/<int:pk>/add/", amv.amendment_add, name="amendment_add"),
    path("votes/amendments/<int:pk>/<int:aid>/", amv.amendment_edit, name="amendment_edit"),
    path(
        "votes/amendments/<int:pk>/<int:aid>/remove/",
        amv.amendment_remove,
        name="amendment_remove",
    ),
    path("votes/amendments/<int:pk>/teller/", amv.amendment_teller, name="amendment_teller"),
    path("votes/amendments/<int:pk>/open/", amv.amendment_open, name="amendment_open"),
    path("votes/amendments/<int:pk>/cast/", amv.amendment_cast, name="amendment_cast"),
    path("votes/amendments/<int:pk>/certify/", amv.amendment_certify, name="amendment_certify"),
    path(
        "votes/amendments/<int:pk>/copies/<int:copy_id>/",
        amv.amendment_copy_file,
        name="amendment_copy_file",
    ),
    path(
        "votes/amendments/<int:pk>/copies/make/",
        amv.amendment_copy_make,
        name="amendment_copy_make",
    ),
    path(
        "votes/amendments/<int:pk>/instrument/",
        amv.amendment_instrument,
        name="amendment_instrument",
    ),
    path("votes/amendments/<int:pk>/signed/", amv.amendment_signed, name="amendment_signed"),
    path("votes/amendments/<int:pk>/recorded/", amv.amendment_recorded, name="amendment_recorded"),
    path(
        "votes/amendments/as-amended/<str:document>/",
        amv.amendment_as_amended,
        name="amendment_as_amended",
    ),
    # Paper amendment ballots (2026-12-18): the teller's pages.
    path(
        "votes/amendments/<int:pk>/paper/<int:scan_id>/",
        apv.paper_scan,
        name="amendment_paper_scan",
    ),
    path(
        "votes/amendments/<int:pk>/paper/<int:scan_id>/files/<int:file_id>/",
        apv.paper_file,
        name="amendment_paper_file",
    ),
    path(
        "votes/amendments/<int:pk>/paper/mailed/", apv.paper_mailed, name="amendment_paper_mailed"
    ),
    # The one public page of paper ballots (owner's card 2026-12-18, "Photo
    # upload by code; voting signs in"): a photo of the signed ballot only.
    re_path(
        r"^ballot-photo/(?P<token>\d{1,12}-[A-Za-z0-9_-]{43})/$",
        apv.photo_start,
        name="amendment_photo_start",
    ),
    path("ballot-photo/", apv.photo, name="amendment_photo"),
    path("ballot-photo/done/", apv.photo_done, name="amendment_photo_done"),
    path("ballot/<str:token>/", views.ballot_link, name="ballot_link"),
    path("votes/<int:pk>/", views.vote_detail, name="vote_detail"),
    path("votes/<int:pk>/reviewer/", stv.vote_reviewer, name="vote_reviewer"),
    path("votes/<int:pk>/absentee-count/", stv.vote_certify, name="vote_certify"),
    path("votes/<int:pk>/who-voted.csv", views.vote_who_voted_csv, name="vote_who_voted_csv"),
    re_path(
        r"^votes/(?P<pk>[0-9]+)/(?P<action>cast|open|close|extend)/$",
        views.vote_action,
        name="vote_action",
    ),
    # D120: documents of a vote, election or survey (manage while a draft;
    # the frozen set's files after opening).
    *[
        p
        for kind, prefix in (("vote", "votes"), ("election", "elections"), ("survey", "surveys"))
        for p in (
            path(
                f"{prefix}/<int:pk>/documents/",
                vdv.documents_manage,
                {"kind": kind},
                name=f"{kind}_documents",
            ),
            path(
                f"{prefix}/<int:pk>/documents/<int:item>/",
                vdv.document_file,
                {"kind": kind},
                name=f"{kind}_document_file",
            ),
        )
    ],
]
