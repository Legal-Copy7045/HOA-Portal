from django.urls import path, re_path

from accounts import (
    access_review,
    board_views,
    connector_views,
    insights_views,
    phone_views,
    recovery_views,
    reminder_views,
    rollout_views,
    signin_help,
    signin_methods,
    suspension_views,
    views,
)

urlpatterns = [
    # D-SIGNIN-EASY (owner 2026-12-21): Sign-in insights and passwords (System administration).
    path("ops/signins/", insights_views.signin_insights_page, name="signin_insights"),
    path("ops/signins/passwords/", insights_views.password_remove, name="password_purge"),
    path("signin/passkey-canceled/", insights_views.passkey_canceled, name="passkey_canceled"),
    # Suspend and remove a login (D-SUSPEND): the list, and the steps (POST only).
    path("board/logins/suspended/", suspension_views.suspended_logins, name="suspended_logins"),
    path("board/logins/<int:pk>/suspend/", suspension_views.login_suspend, name="login_suspend"),
    path("board/logins/suspend/", suspension_views.login_suspend_staff, name="login_suspend_staff"),
    path(
        "board/logins/<int:pk>/remove/",
        suspension_views.login_remove_propose,
        name="login_remove_propose",
    ),
    path(
        "board/logins/suspensions/<int:pk>/confirm/",
        suspension_views.login_suspension_confirm,
        name="login_suspension_confirm",
    ),
    path(
        "board/logins/suspensions/<int:pk>/lift/",
        suspension_views.login_suspension_lift,
        name="login_suspension_lift",
    ),
    path(
        "board/logins/removals/<int:pk>/decide/",
        suspension_views.login_removal_decide,
        name="login_removal_decide",
    ),
    path("invite/accept/", views.invite_accept, name="invite_accept"),
    path("signin/console/<str:token>/", views.console_signin, name="console_signin"),
    path("account/passkey-later/", views.passkey_later, name="passkey_later"),
    path("board/onboarding/", views.onboarding, name="onboarding"),
    # Printed invitation letters (0.55, feature paper_invitations): a sign-in
    # step where the letter's code is typed. Before the token route.
    path("invite/code/", views.invite_code, name="invite_code"),
    # D-OWNER-SETUP: one code per home, then "Which owner are you?".
    path("invite/who/", views.invite_who, name="invite_who"),
    path("invite/<str:token>/", views.invite_landing, name="invite_landing"),
    # Roll-out (0.55): the board's batches, reminders and letters.
    path("board/rollout/", rollout_views.rollout_page, name="rollout"),
    path("board/rollout/send/", rollout_views.rollout_send, name="rollout_send"),
    path("board/rollout/remind/", rollout_views.rollout_remind, name="rollout_remind"),
    path("board/rollout/letters/", rollout_views.rollout_letters, name="rollout_letters"),
    path(
        "board/rollout/letters/mail/",
        rollout_views.rollout_letters_mail,
        name="rollout_letters_mail",
    ),
    path(
        "board/rollout/email-letters/mail/",
        rollout_views.rollout_email_requests_mail,
        name="rollout_email_requests_mail",
    ),
    path(
        "board/rollout/letters/mailed/",
        rollout_views.rollout_letters_mailed,
        name="rollout_letters_mailed",
    ),
    path("account/enroll-code/", views.enroll_with_code, name="enroll_with_code"),
    # Phone sign-in codes (D164): the sign-in step, then the person's own setup.
    path("account/phone/code/", phone_views.phone_authenticate, name="mfa_phone_authenticate"),
    path("account/phone/", phone_views.phone_setup, name="mfa_phone_setup"),
    path("account/phone/confirm/", phone_views.phone_confirm, name="mfa_phone_confirm"),
    path("account/phone/remove/", phone_views.phone_remove, name="mfa_phone_remove"),
    # EXP-003: a new code to the current number before sign-in details change.
    path("account/phone/check/", phone_views.phone_reconfirm, name="mfa_phone_reconfirm"),
    # D-SIGNIN-EMAIL: the person's own sign-in email, from My profile (no id in the URL).
    path("account/sign-in-email/", phone_views.signin_email, name="signin_email"),
    # BUG-001/002: a passkey or app added from a phone-code session (board and staff wait).
    path("account/new-sign-in-method/", phone_views.new_method, name="mfa_new_method"),
    # D-SIMPLER: "This wasn't me" from the email about one (a signed link).
    path(
        "account/new-sign-in-method/not-me/<str:token>/",
        phone_views.new_method_not_me,
        name="mfa_new_method_not_me",
    ),
    path("account/sign-out-others/", views.sign_out_others, name="sign_out_others"),
    # 0.60.0: the signed-in login's own reminders (homeowner side only to turn off).
    path(
        "account/reminders/<slug:key>/off/",
        reminder_views.reminder_dismiss,
        name="mfa_reminder_dismiss",
    ),
    path(
        "account/reminders/<slug:key>/on/",
        reminder_views.reminder_restore,
        name="mfa_reminder_restore",
    ),
    path(
        "board/new-sign-in-methods/",
        phone_views.new_method_confirmations,
        name="new_method_confirmations",
    ),
    path("account/setup-expired/", views.account_setup_expired, name="account_setup_expired"),
    path("account/setup/done/", views.account_setup_done, name="account_setup_done"),
    # Can't sign in? (D62): the guided help, all sign-in steps.
    path("sign-in-help/", signin_help.signin_help, name="signin_help"),
    path("sign-in-help/lost-device/", signin_help.signin_help_device, name="signin_help_device"),
    path("sign-in-help/setup-link/", signin_help.signin_help_setup, name="signin_help_setup"),
    path("sign-in-help/no-email/", signin_help.signin_help_email, name="signin_help_email"),
    # D-OWNER-SETUP: "This wasn't me" from the set-up email.
    path("sign-in-help/not-me/<str:token>/", views.signup_not_me, name="signup_not_me"),
    path("sign-in-help/locked-out/", signin_help.signin_help_locked, name="signin_help_locked"),
    # Self-service account recovery (D58): sign-in steps, then signed-in pages.
    path("sign-in-help/recover/", recovery_views.recovery_request, name="recovery_request"),
    path(
        "sign-in-help/recover/continue/",
        recovery_views.recovery_continue,
        name="recovery_continue",
    ),
    path("sign-in-help/recover/<str:token>/", recovery_views.recovery_link, name="recovery_link"),
    path(
        "account/recovery/",
        recovery_views.account_recovery_status,
        name="account_recovery_status",
    ),
    path("board/recoveries/<int:pk>/", recovery_views.recovery_board, name="recovery_board"),
    # D104: two board members shorten a waiting recovery.
    path(
        "board/recoveries/<int:pk>/shorten/",
        recovery_views.recovery_shorten,
        name="recovery_shorten",
    ),
    path(
        "board/recoveries/<int:pk>/shorten/<int:sid>/",
        recovery_views.recovery_shorten_decide,
        name="recovery_shorten_decide",
    ),
    path("board/invitations/", board_views.invitations, name="invitations"),
    path("board/people/<int:pk>/invite/", board_views.invite_person, name="invite_person"),
    re_path(
        r"^board/invitations/(?P<pk>[0-9]+)/(?P<action>resend|revoke)/$",
        board_views.invitation_action,
        name="invitation_action",
    ),
    path("board/people/<int:pk>/reset/", board_views.reset_start, name="reset_start"),
    re_path(
        r"^board/resets/(?P<pk>[0-9]+)/(?P<decision>approve|cancel)/$",
        board_views.reset_decide,
        name="reset_decide",
    ),
    path("board/access-review/", access_review.access_review, name="access_review"),
    path(
        "board/access-review/record/",
        access_review.access_review_record,
        name="access_review_record",
    ),
    # Sign-in methods list (owner 2026-12-07): the board's CSV from People.
    path(
        "board/people/sign-in-methods.csv",
        signin_methods.signin_methods_csv,
        name="people_signin_methods",
    ),
    # D-CONNECTOR (owner 2026-12-21): the Claude connector. The person's own page and the
    # consent page need a signed-in board member; the token, revoke and MCP endpoints and the
    # two metadata documents are called by Claude's servers (the token is the credential).
    path("account/claude/", connector_views.connector_page, name="connector_page"),
    path("ops/claude/", connector_views.connector_admin, name="connector_admin"),
    path("oauth/authorize", connector_views.oauth_authorize, name="oauth_authorize"),
    path("oauth/token", connector_views.oauth_token, name="oauth_token"),
    path("oauth/revoke", connector_views.oauth_revoke, name="oauth_revoke"),
    path("mcp", connector_views.mcp_endpoint, name="mcp_endpoint"),
    path(
        ".well-known/oauth-authorization-server",
        connector_views.oauth_server_metadata,
        name="oauth_server_metadata",
    ),
    path(
        ".well-known/oauth-protected-resource",
        connector_views.oauth_resource_metadata,
        name="oauth_resource_metadata",
    ),
    path(
        ".well-known/oauth-protected-resource/mcp",
        connector_views.oauth_resource_metadata,
        name="oauth_resource_metadata_mcp",
    ),
]
