# CodeRabbit whole-repo sweep report

Snapshot: main at `2ac02b0`. Started Sat 9:29 PM ET (running).

1/26 areas reviewed; findings 26 major, 28 minor; rate-limit waits 0

## Areas

| # | Area | Files | PR | Asked | Review start | Minutes | Asks | Rate hits | Findings |
|---|---|---|---|---|---|---|---|---|---|
| 1 | signin-security | 90 | #347 | Sat 9:31 PM ET | Sat 9:31 PM ET | 24.9 | 1 | 0 | 26 major, 28 minor |
| 2 | payments | 46 | - | - | - | - | 0 | 0 | pending |
| 3 | ledger-money-1 | 85 | - | - | - | - | 0 | 0 | pending |
| 4 | ledger-money-2 | 85 | - | - | - | - | 0 | 0 | pending |
| 5 | no-login-pages | 28 | - | - | - | - | 0 | 0 | pending |
| 6 | scoping | 60 | - | - | - | - | 0 | 0 | pending |
| 7 | governance | 69 | - | - | - | - | 0 | 0 | pending |
| 8 | mail-notices-1 | 49 | - | - | - | - | 0 | 0 | pending |
| 9 | mail-notices-2 | 48 | - | - | - | - | 0 | 0 | pending |
| 10 | uploads-pdf | 55 | - | - | - | - | 0 | 0 | pending |
| 11 | infra-ci-1 | 47 | - | - | - | - | 0 | 0 | pending |
| 12 | infra-ci-2 | 47 | - | - | - | - | 0 | 0 | pending |
| 13 | operations | 39 | - | - | - | - | 0 | 0 | pending |
| 14 | community-ai-1 | 56 | - | - | - | - | 0 | 0 | pending |
| 15 | community-ai-2 | 56 | - | - | - | - | 0 | 0 | pending |
| 16 | core-rest-1 | 60 | - | - | - | - | 0 | 0 | pending |
| 17 | core-rest-2 | 59 | - | - | - | - | 0 | 0 | pending |
| 18 | templates-1 | 90 | - | - | - | - | 0 | 0 | pending |
| 19 | templates-2 | 90 | - | - | - | - | 0 | 0 | pending |
| 20 | templates-3 | 90 | - | - | - | - | 0 | 0 | pending |
| 21 | templates-4 | 90 | - | - | - | - | 0 | 0 | pending |
| 22 | templates-5 | 90 | - | - | - | - | 0 | 0 | pending |
| 23 | templates-6 | 90 | - | - | - | - | 0 | 0 | pending |
| 24 | templates-7 | 90 | - | - | - | - | 0 | 0 | pending |
| 25 | templates-8 | 89 | - | - | - | - | 0 | 0 | pending |
| 26 | rest | 2 | - | - | - | - | 0 | 0 | pending |

## How CodeRabbit rate-limited us

- Review time: 24.9 to 24.9 min, average 24.9 min.
- Rate-limit or no-response waits: 0.

## Findings

### signin-security (PR #347): 54
- **F001 major** The new login-preservation command makes the demo rebuild responsible for carrying forward restrictions on real logins, but the rebuild takes ownership from a s ([comment](https://github.com/Legal-Copy7045/HOA-Portal/pull/347#pullrequestreview-6427917379))
- **F002 major** The new rotation implementation transfers credential readability between key configurations without coordinating that transfer with the web process that accepts ([comment](https://github.com/Legal-Copy7045/HOA-Portal/pull/347#pullrequestreview-6427917379))
- **F003 major** `accounts/home_signup.py:186` Authorization Bypass ([comment](https://github.com/Legal-Copy7045/HOA-Portal/pull/347#discussion_r4991100982))
- **F004 major** `accounts/keep_logins.py:123` Broken Authentication ([comment](https://github.com/Legal-Copy7045/HOA-Portal/pull/347#discussion_r4991100985))
- **F005 major** `accounts/keep_logins.py:133` Authorization Bypass ([comment](https://github.com/Legal-Copy7045/HOA-Portal/pull/347#discussion_r4991100990))
- **F006 major** `accounts/management/commands/breakglass_enrollment_code.py:55` Medium: Count usable authenticators before refusing break-glass enrollment. ([comment](https://github.com/Legal-Copy7045/HOA-Portal/pull/347#discussion_r4991100995))
- **F007 major** `accounts/management/commands/keep_logins.py:39` Sensitive Data Exposure ([comment](https://github.com/Legal-Copy7045/HOA-Portal/pull/347#discussion_r4991100998))
- **F008 major** `accounts/mfa_adapter.py:22` Serialize the last-passkey check with its deletion. ([comment](https://github.com/Legal-Copy7045/HOA-Portal/pull/347#discussion_r4991101001))
- **F009 major** `accounts/mfa_adapter.py:22` High — Require a usable replacement before removing a method. ([comment](https://github.com/Legal-Copy7045/HOA-Portal/pull/347#discussion_r4991101005))
- **F010 major** `accounts/mfa_reset.py:69` High: Do not reactivate an older reset after replacement redemption. ([comment](https://github.com/Legal-Copy7045/HOA-Portal/pull/347#discussion_r4991101006))
- **F011 major** `accounts/new_methods.py:162` Authorization Bypass ([comment](https://github.com/Legal-Copy7045/HOA-Portal/pull/347#discussion_r4991101010))
- **F012 major** `accounts/recovery.py:436` Broken Authentication ([comment](https://github.com/Legal-Copy7045/HOA-Portal/pull/347#discussion_r4991101023))
- **F013 major** `accounts/recovery_views.py:338` Expose approval when the rule permits the proposer to approve. ([comment](https://github.com/Legal-Copy7045/HOA-Portal/pull/347#discussion_r4991101022))
- **F014 major** `accounts/services.py:459` Broken Authentication ([comment](https://github.com/Legal-Copy7045/HOA-Portal/pull/347#discussion_r4991101032))
- **F015 major** `accounts/suspension.py:287` High: Count only board logins with usable strong authenticators. ([comment](https://github.com/Legal-Copy7045/HOA-Portal/pull/347#discussion_r4991104234))
- **F016 major** `accounts/suspension.py:446` Broken Authentication ([comment](https://github.com/Legal-Copy7045/HOA-Portal/pull/347#discussion_r4991104238))
- **F017 major** `accounts/suspension.py:561` Major — Serialize suspension and removal approver-floor checks. ([comment](https://github.com/Legal-Copy7045/HOA-Portal/pull/347#discussion_r4991104241))
- **F018 major** `accounts/twilio_verify.py:311` Broken Authentication ([comment](https://github.com/Legal-Copy7045/HOA-Portal/pull/347#discussion_r4991101045))
- **F019 major** `core/approval_rules.py:1836` Major: an approval-amount loosening whose proposer is not a board member crashes `apply_due`. ([comment](https://github.com/Legal-Copy7045/HOA-Portal/pull/347#discussion_r4991104246))
- **F020 major** `core/credential_checks.py:1616` Sensitive Data Exposure ([comment](https://github.com/Legal-Copy7045/HOA-Portal/pull/347#discussion_r4991104254))
- **F021 major** `core/credentials.py:2410` Serialize the vendor-key read and save so a concurrent rotation keeps the intermediate key. ([comment](https://github.com/Legal-Copy7045/HOA-Portal/pull/347#discussion_r4991104257))
- **F022 major** `core/kek_rotation.py:72` High severity: Do not require replaced credentials to open. ([comment](https://github.com/Legal-Copy7045/HOA-Portal/pull/347#discussion_r4991104261))
- **F023 major** `core/kek_rotation.py:79` High severity: Include retained messages in the key rotation. ([comment](https://github.com/Legal-Copy7045/HOA-Portal/pull/347#discussion_r4991104263))
- **F024 major** `core/policy.py:1115` Medium: Keep contacts active until the account actually closes. ([comment](https://github.com/Legal-Copy7045/HOA-Portal/pull/347#discussion_r4991101054))
- **F025 major** `core/recovery_kit.py:126` Major: the "out of date" check counts changes from the download, not from when the kit was made. ([comment](https://github.com/Legal-Copy7045/HOA-Portal/pull/347#discussion_r4991104276))
- **F026 major** `core/settings/base.py:638` High: Handle an empty HSTS override before parsing it. ([comment](https://github.com/Legal-Copy7045/HOA-Portal/pull/347#discussion_r4991104291))
- **F027 minor** `accounts/access_review.py:88` Low: Do not recommend suspending every former owner. ([comment](https://github.com/Legal-Copy7045/HOA-Portal/pull/347#discussion_r4991100981))
- **F028 minor** `accounts/home_signup.py:698` Low — Make the pending check and non-replacing creation atomic. ([comment](https://github.com/Legal-Copy7045/HOA-Portal/pull/347#discussion_r4991100983))
- **F029 minor** `accounts/keep_logins.py:128` Security Misconfiguration ([comment](https://github.com/Legal-Copy7045/HOA-Portal/pull/347#discussion_r4991100987))
- **F030 minor** `accounts/mfa_reset.py:148` Lock the subject row before checking for a pending reset. ([comment](https://github.com/Legal-Copy7045/HOA-Portal/pull/347#discussion_r4991101007))
- **F031 minor** `accounts/mfa_reset.py:293` Check the send result before recording `mfa_reset.subject_told`. ([comment](https://github.com/Legal-Copy7045/HOA-Portal/pull/347#discussion_r4991101008))
- **F032 minor** `accounts/phone_signin.py:406` Concurrent sends can exceed the shared IP and community send limits. ([comment](https://github.com/Legal-Copy7045/HOA-Portal/pull/347#discussion_r4991101014))
- **F033 minor** `accounts/phone_signin.py:951` Low — Do not report a failed text as sent. ([comment](https://github.com/Legal-Copy7045/HOA-Portal/pull/347#discussion_r4991101017))
- **F034 minor** `accounts/recovery_shorten.py:409` Report the actual approval in the recovery notice. ([comment](https://github.com/Legal-Copy7045/HOA-Portal/pull/347#discussion_r4991101021))
- **F035 minor** `accounts/rollout.py:799` Low severity: render the final letter before committing its new code. ([comment](https://github.com/Legal-Copy7045/HOA-Portal/pull/347#discussion_r4991101027))
- **F036 minor** `accounts/services.py:106` Low — Exclude only resets that still provide a usable next step. ([comment](https://github.com/Legal-Copy7045/HOA-Portal/pull/347#discussion_r4991101031))
- **F037 minor** `accounts/setup_requests.py:48` Low: Resolve setup requests after delivery, not invitation creation. ([comment](https://github.com/Legal-Copy7045/HOA-Portal/pull/347#discussion_r4991101033))
- **F038 minor** `accounts/signals.py:69` Do not fail sign-in when recovery was already cancelled. ([comment](https://github.com/Legal-Copy7045/HOA-Portal/pull/347#discussion_r4991101036))
- **F039 minor** `accounts/signin_help.py:45` Low: Include the passwordless sign-in path in recovery instructions. ([comment](https://github.com/Legal-Copy7045/HOA-Portal/pull/347#discussion_r4991101040))
- **F040 minor** `accounts/stronger_signin.py:124` Preserve first-enrollment history in the adoption count. ([comment](https://github.com/Legal-Copy7045/HOA-Portal/pull/347#discussion_r4991101043))
- **F041 minor** `accounts/suspension.py:263` Low: Record the household override after the step succeeds. ([comment](https://github.com/Legal-Copy7045/HOA-Portal/pull/347#discussion_r4991104231))
- **F042 minor** `accounts/views.py:339` Low severity: expire the session send limit before offering an hourly retry. ([comment](https://github.com/Legal-Copy7045/HOA-Portal/pull/347#discussion_r4991101048))
- **F043 minor** `core/conflicts.py:465` Low: Include former-owner conflicts in coverage checks. ([comment](https://github.com/Legal-Copy7045/HOA-Portal/pull/347#discussion_r4991104253))
- **F044 minor** `core/elevation.py:250` Low severity: Keep failed notice deliveries retryable. ([comment](https://github.com/Legal-Copy7045/HOA-Portal/pull/347#discussion_r4991104258))
- **F045 minor** `core/fresh_resume.py:164` Minor: a shorter per-rule check window leaves the user with no way to confirm and no kept change. ([comment](https://github.com/Legal-Copy7045/HOA-Portal/pull/347#discussion_r4991104259))
- **F046 minor** `core/keys_views.py:729` Low severity: Report the sending-method notice period. ([comment](https://github.com/Legal-Copy7045/HOA-Portal/pull/347#discussion_r4991104269))
- **F047 minor** `core/policy.py:1177` Information Disclosure ([comment](https://github.com/Legal-Copy7045/HOA-Portal/pull/347#discussion_r4991104272))
- **F048 minor** `core/policy.py:1396` Low: Exclude inactive logins from permission coverage. ([comment](https://github.com/Legal-Copy7045/HOA-Portal/pull/347#discussion_r4991101058))
- **F049 minor** `core/role_map.py:662` Low severity: Read the W-9 disposal rule for W-9 notes. ([comment](https://github.com/Legal-Copy7045/HOA-Portal/pull/347#discussion_r4991104284))
- **F050 minor** `core/role_map.py:805` Low severity: Derive the disposal badge from the configured wait. ([comment](https://github.com/Legal-Copy7045/HOA-Portal/pull/347#discussion_r4991104287))
- **F051 minor** `core/role_map_views.py:55` Low severity: Use the normalized role returned by `build()`. ([comment](https://github.com/Legal-Copy7045/HOA-Portal/pull/347#discussion_r4991104283))
- **F052 minor** `core/security_views.py:63` Minor: the lowering message ignores the `security.lower` approval rule. ([comment](https://github.com/Legal-Copy7045/HOA-Portal/pull/347#discussion_r4991104289))
- **F053 minor** `core/setup_mode.py:266` Low severity: Preserve the selected sole-board completion basis. ([comment](https://github.com/Legal-Copy7045/HOA-Portal/pull/347#discussion_r4991104293))
- **F054 minor** `core/sole_board.py:293` Validate the sole-member step input before recording the completion. ([comment](https://github.com/Legal-Copy7045/HOA-Portal/pull/347#discussion_r4991104296))

