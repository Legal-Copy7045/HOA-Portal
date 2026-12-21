from django.urls import path, re_path

from ledger import (
    capital_contribution_views,
    chargeback_views,
    collect_views,
    controls_views,
    disbursement_views,
    golive_views,
    investment_views,
    reserve_views,
    views,
    views_finextras,
    writeoff_views,
    yearly_summary_views,
)
from ledger.bankfeeds import views as bank_views

urlpatterns = [
    path("budget/", views.owner_budget, name="owner_budget"),
    path("my-account/", views.my_account, name="my_account"),
    path("my-account/<int:lot_id>/statement.pdf", views.my_statement_pdf, name="my_statement_pdf"),
    # D202: a home's yearly summary, the owner's own eras only.
    path(
        "my-account/<int:lot_id>/yearly-summary/",
        yearly_summary_views.my_yearly_summary,
        name="my_yearly_summary",
    ),
    path(
        "my-account/<int:lot_id>/yearly-summary.pdf",
        yearly_summary_views.my_yearly_summary_pdf,
        name="my_yearly_summary_pdf",
    ),
    path("finance/overview/", views.finance_overview, name="finance_overview"),
    path("finance/ledger/", views.ledger_home, name="ledger_home"),
    path("finance/ledger/lot/<int:pk>/", views.lot_ledger, name="lot_ledger"),
    # D202: the whole year for the board, manager and auditor, eras marked.
    path(
        "finance/ledger/lot/<int:pk>/yearly-summary/",
        yearly_summary_views.lot_yearly_summary,
        name="lot_yearly_summary",
    ),
    path(
        "finance/ledger/lot/<int:pk>/yearly-summary.pdf",
        yearly_summary_views.lot_yearly_summary_pdf,
        name="lot_yearly_summary_pdf",
    ),
    path("finance/ledger/record-payments/", views.record_payments, name="record_payments"),
    # Charge-backs (0.54.0): Owner accounts → a home's account → Charge back a cost.
    path(
        "finance/ledger/lot/<int:pk>/charge-back/",
        chargeback_views.lot_chargeback,
        name="lot_chargeback",
    ),
    path(
        "finance/ledger/charge-backs/<int:pk>/",
        chargeback_views.chargeback_detail,
        name="chargeback_detail",
    ),
    path(
        "finance/ledger/charge-backs/<int:pk>/file/<int:file_id>/",
        chargeback_views.chargeback_file,
        name="chargeback_file",
    ),
    re_path(
        r"^finance/ledger/lot/(?P<pk>[0-9]+)/do/(?P<action>[a-z]+)/$",
        views.lot_ledger_action,
        name="lot_ledger_action",
    ),
    # Owner 2026-12-02: send one home's statement now (email or mail).
    path(
        "finance/ledger/lot/<int:pk>/send-statement/",
        views.lot_statement_send,
        name="lot_statement_send",
    ),
    re_path(
        r"^finance/ledger/lot/(?P<pk>[0-9]+)/(?P<kind>statement|reminder)\.pdf$",
        views.lot_statement_pdf,
        name="lot_statement_pdf",
    ),
    re_path(
        r"^finance/ledger/lot/(?P<pk>[0-9]+)/notice-(?P<kind>statement|first|second|final)\.pdf$",
        views.lot_notice_pdf,
        name="lot_notice_pdf",
    ),
    path("finance/letters/", views.letters_settings, name="letters_settings"),
    path(
        "finance/letters/welcome-sample.pdf",
        views.welcome_letter_preview,
        name="welcome_letter_preview",
    ),
    path("finance/accounting/", views.accounting, name="accounting"),
    path("finance/accounting/export.csv", views.accounting_export, name="accounting_export"),
    path("finance/accounting/1099-<int:year>.csv", views.accounting_1099, name="accounting_1099"),
    path("finance/accounting/reconcile/", views.reconcile, name="reconcile"),
    path("finance/collections/<int:pk>/letter/", views.collection_letter, name="collection_letter"),
    path(
        "finance/collections/<int:pk>/paper-copy/",
        views.collection_paper_copy,
        name="collection_paper_copy",
    ),
    # D155: postage for a notice mailed by hand, charged to the owner.
    path(
        "finance/collections/<int:pk>/mailing-cost/",
        views.collection_mailing_cost,
        name="collection_mailing_cost",
    ),
    re_path(
        r"^finance/collections/(?P<pk>[0-9]+)/reprint-(?P<kind>statement|first|second|final)\.pdf$",
        views.collection_notice_pdf,
        name="collection_notice_pdf",
    ),
    # Bad-debt write-offs (0.55.0): under Collections.
    path("finance/collections/write-offs/", writeoff_views.writeoffs_list, name="writeoffs"),
    path(
        "finance/collections/write-offs/home/<int:pk>/new/",
        writeoff_views.writeoff_new,
        name="writeoff_new",
    ),
    path(
        "finance/collections/write-offs/<int:pk>/",
        writeoff_views.writeoff_detail,
        name="writeoff_detail",
    ),
    re_path(
        r"^finance/collections/write-offs/(?P<pk>[0-9]+)/do/(?P<action>[a-z]+)/$",
        writeoff_views.writeoff_action,
        name="writeoff_action",
    ),
    # What the association owes, by age (0.55.0): under Invoices.
    path("finance/invoices/payables/", writeoff_views.payables_aging, name="payables_aging"),
    path(
        "finance/invoices/payables/vendor/<int:pk>/",
        writeoff_views.vendor_statement,
        name="vendor_statement",
    ),
    path(
        "finance/invoices/payables/vendor/<int:pk>/statement.csv",
        writeoff_views.vendor_statement_csv,
        name="vendor_statement_csv",
    ),
    path("finance/collections/", views.collections, name="collections"),
    # Go-live (D169): the stage carried over, opening statements, double payments.
    path(
        "finance/collections/home/<int:pk>/carried-stage/",
        golive_views.collection_carry_over,
        name="collection_carry_over",
    ),
    path(
        "finance/opening-statements/",
        golive_views.opening_statements_page,
        name="opening_statements",
    ),
    # G4 (go-live plan): each home's balance from the previous manager.
    path(
        "finance/opening-balances/",
        golive_views.opening_import_page,
        name="ledger_opening_import",
    ),
    path(
        "finance/opening-statements/sample.pdf",
        golive_views.opening_statement_sample,
        name="opening_statement_sample",
    ),
    path(
        "finance/opening-statements/account/<int:pk>/resend/",
        golive_views.opening_statement_resend,
        name="opening_statement_resend",
    ),
    path(
        "finance/double-payments/",
        golive_views.double_payments_page,
        name="double_payments",
    ),
    path(
        "finance/double-payments/account/<int:pk>/checked/",
        golive_views.double_payment_check,
        name="double_payment_check",
    ),
    # The collection policy timeline and returned checks (0.55.0).
    path(
        "finance/collections/home/<int:pk>/step/",
        collect_views.collection_step,
        name="collection_step",
    ),
    path(
        "finance/collections/former-owner/<int:pk>/step/",
        collect_views.former_owner_step,
        name="former_owner_step",
    ),
    path(
        "finance/collections/<int:pk>/referral-packet.pdf",
        collect_views.collection_referral_packet,
        name="collection_referral_packet",
    ),
    path(
        "finance/ledger/entry/<int:pk>/returned-check/",
        collect_views.returned_check,
        name="returned_check",
    ),
    path("finance/collections/<int:pk>/", views.collection_detail, name="collection_detail"),
    re_path(
        r"^finance/collections/(?P<pk>[0-9]+)/do/(?P<action>[a-z_]+)/$",
        views.collection_action,
        name="collection_action",
    ),
    path("finance/budgets/", views.budgets, name="budgets"),
    path("finance/budgets/<int:pk>/", views.budget_detail, name="budget_detail"),
    # Historic budgets (owner, 2026-11-30): read-only, from the imported history.
    path(
        "finance/budgets/historic/<int:fiscal_year>/",
        views.historic_budget,
        name="historic_budget",
    ),
    # Investments (0.54.0): CDs, Treasuries, money market and brokerage.
    path("finance/investments/", investment_views.investments, name="investments"),
    path(
        "finance/investments/<int:pk>/",
        investment_views.investment_detail,
        name="investment_detail",
    ),
    # Reserve plan (reserves)
    path("finance/reserves/", reserve_views.reserve_plan_page, name="reserve_plan"),
    path(
        "finance/reserves/component/<int:pk>/",
        reserve_views.reserve_component,
        name="reserve_component",
    ),
    re_path(
        r"^finance/reserves/component/(?P<pk>[0-9]+)/do/(?P<action>archive|restore|remove)/$",
        reserve_views.reserve_component_action,
        name="reserve_component_action",
    ),
    path("finance/reserves/adopt/", reserve_views.reserve_adopt, name="reserve_adopt"),
    # Finance extras (0.55).
    path("finance/reserves/import/", views_finextras.reserve_import_page, name="reserve_import"),
    path(
        "finance/reserves/import/template.csv",
        views_finextras.reserve_import_template,
        name="reserve_import_template",
    ),
    path(
        "finance/reserves/import/<int:pk>/",
        views_finextras.reserve_import_detail,
        name="reserve_import_detail",
    ),
    path("finance/accounting/loans/", views_finextras.interfund_loans, name="interfund_loans"),
    path(
        "finance/accounting/loans/<int:pk>/", views_finextras.interfund_loan, name="interfund_loan"
    ),
    path("finance/accounting/petty-cash/", views_finextras.petty_cash_page, name="petty_cash"),
    path(
        "finance/accounting/payment-slips/",
        views_finextras.payment_slips_page,
        name="payment_slips",
    ),
    path(
        "my-account/<int:lot_id>/payment-slips.pdf",
        views_finextras.my_payment_slips,
        name="my_payment_slips",
    ),
    path("finance/reserves/projection.csv", reserve_views.reserve_export, name="reserve_export"),
    path("reserves/", reserve_views.reserve_summary, name="reserve_summary"),
    path("resale/", views.resales, name="resales"),
    path("resale/<int:pk>/", views.resale_detail, name="resale_detail"),
    re_path(
        r"^resale/(?P<pk>[0-9]+)/do/(?P<action>[a-z_]+)/$",
        views.resale_action,
        name="resale_action",
    ),
    path("resale/<int:pk>/certificate.pdf", views.resale_pdf, name="resale_pdf"),
]

# Bank feed (bankfeeds, optional feature "bank_feeds"; SimpleFIN and statement import, D123).
urlpatterns += [
    path("finance/accounting/bank/", bank_views.bank_feed, name="bank_feed"),
    path("finance/accounting/bank/connect/", bank_views.bank_connect, name="bank_connect"),
    path("finance/accounting/bank/add/", bank_views.bank_account_add, name="bank_account_add"),
    path("finance/accounting/bank/import/", bank_views.bank_import, name="bank_import"),
    path(
        "finance/accounting/bank/import/<int:pk>/",
        bank_views.bank_import_review,
        name="bank_import_review",
    ),
    path(
        "finance/accounting/bank/import/<int:pk>/file/",
        bank_views.bank_import_file,
        name="bank_import_file",
    ),
    path("finance/accounting/bank/match/", bank_views.bank_match, name="bank_match"),
    path("finance/accounting/bank/<int:pk>/sync/", bank_views.bank_sync, name="bank_sync"),
    path(
        "finance/accounting/bank/<int:pk>/disconnect/",
        bank_views.bank_disconnect,
        name="bank_disconnect",
    ),
]

# Disbursements (D52, optional feature "disbursements").
urlpatterns += [
    path("finance/disbursements/", disbursement_views.disbursements, name="disbursements"),
    path(
        "finance/disbursements/new/", disbursement_views.disbursement_new, name="disbursement_new"
    ),
    path(
        "finance/disbursements/<int:pk>/",
        disbursement_views.disbursement_detail,
        name="disbursement_detail",
    ),
    re_path(
        r"^finance/disbursements/(?P<pk>[0-9]+)/do/(?P<action>[a-z]+)/$",
        disbursement_views.disbursement_action,
        name="disbursement_action",
    ),
    path(
        "finance/disbursements/<int:pk>/register/",
        disbursement_views.disbursement_register,
        name="disbursement_register",
    ),
    path(
        "finance/disbursements/<int:pk>/checks.pdf",
        disbursement_views.disbursement_checks_pdf,
        name="disbursement_checks_pdf",
    ),
    path(
        "finance/disbursements/check-printing/",
        disbursement_views.check_print_settings,
        name="check_print_settings",
    ),
    path(
        "finance/disbursements/check-alignment.pdf",
        disbursement_views.check_alignment_pdf,
        name="check_alignment_pdf",
    ),
]

# Books and close (D69-D71).
from ledger.books.urls import urlpatterns as _books  # noqa: E402

urlpatterns += _books
# Finance options (D80 interest, D81 cash-flow forecast, D82 legal collection),
# each an optional feature (core.features).
from ledger import finance_option_views as fov  # noqa: E402

urlpatterns += [
    path("finance/interest/", fov.interest_page, name="interest"),
    path("finance/cash-flow/", fov.cashflow_page, name="cashflow"),
    path("finance/cash-flow/export/", fov.cashflow_export, name="cashflow_export"),
    path("finance/collections/<int:pk>/legal/", fov.collection_legal, name="collection_legal"),
    path(
        "finance/collections/<int:pk>/legal/files/<int:file_id>/",
        fov.collection_legal_file,
        name="collection_legal_file",
    ),
]

# Finance gaps (D75 special assessments, D76 payment plans, D78 budget preparation).
from ledger import finance_gaps_views as fg  # noqa: E402

urlpatterns += [
    path("finance/special-assessments/", fg.special_assessments_page, name="special_assessments"),
    path(
        "finance/special-assessments/new/",
        fg.special_assessment_new,
        name="special_assessment_new",
    ),
    path(
        "finance/special-assessments/<int:pk>/",
        fg.special_assessment_detail,
        name="special_assessment_detail",
    ),
    re_path(
        r"^finance/special-assessments/(?P<pk>[0-9]+)/do/(?P<action>[a-z]+)/$",
        fg.special_assessment_action,
        name="special_assessment_action",
    ),
    path("finance/payment-plans/", fg.payment_plans_page, name="payment_plans"),
    path(
        "finance/collections/<int:pk>/payment-plan/",
        fg.payment_plan_new,
        name="payment_plan_new",
    ),
    path("finance/payment-plans/<int:pk>/", fg.payment_plan_detail, name="payment_plan_detail"),
    re_path(
        r"^finance/payment-plans/(?P<pk>[0-9]+)/do/(?P<action>[a-z]+)/$",
        fg.payment_plan_action,
        name="payment_plan_action",
    ),
    path(
        "my-account/payment-plan/<int:pk>/agreement.pdf",
        fg.payment_plan_letter,
        name="payment_plan_letter",
    ),
    path(
        "my-account/payment-plan/<int:pk>/agree/",
        fg.payment_plan_acknowledge,
        name="payment_plan_acknowledge",
    ),
    path("finance/budgets/prepare/", fg.budget_prepare, name="budget_prepare"),
    path("finance/budgets/<int:pk>/compare/", fg.budget_compare, name="budget_compare"),
]

# Release 0.49.0: audit export (D105), anomaly checks (D106), budgets and the
# reserve minimum (D115).
from ledger import chart_views, views_049  # noqa: E402

urlpatterns += [
    path("finance/statements/audit-export/", views_049.audit_exports, name="audit_exports"),
    path(
        "finance/statements/audit-export/<int:pk>/download/",
        views_049.audit_export_download,
        name="audit_export_download",
    ),
    # Financial controls (0.55.0): bank signers and segregation of duties.
    path("finance/bank-signers/", controls_views.bank_signers, name="bank_signers"),
    path("finance/duties/", controls_views.finance_duties, name="finance_duties"),
    path("finance/anomalies/", views_049.anomalies_page, name="anomalies"),
    path("finance/anomalies/<int:pk>/", views_049.anomaly_detail, name="anomaly_detail"),
    path("finance/budgets/<int:pk>/do/", views_049.budget_action, name="budget_action"),
    path(
        "finance/budgets/<int:pk>/versions/", views_049.budget_versions_page, name="budget_versions"
    ),
    path(
        "finance/reserves/minimum/", views_049.reserve_minimum_action, name="reserve_minimum_action"
    ),
    path("finance/accounting/lines/", views_049.accounting_lines, name="accounting_lines"),
    # The chart of accounts and the general ledger (0.54.0).
    path("finance/accounting/chart/", chart_views.chart_of_accounts, name="chart_of_accounts"),
    path("finance/accounting/ledger/", chart_views.general_ledger, name="general_ledger"),
    path(
        "finance/accounting/ledger.csv",
        chart_views.general_ledger_csv,
        name="general_ledger_csv",
    ),
    path(
        "finance/budgets/prepare-from-history/<int:fiscal_year>/",
        chart_views.budget_prepare_historic,
        name="budget_prepare_historic",
    ),
]

# Capital contribution on a sale (0.55.0).
urlpatterns += [
    path(
        "finance/capital-contributions/<int:pk>/",
        capital_contribution_views.capital_contribution_detail,
        name="capital_contribution_detail",
    ),
    path(
        "finance/capital-contributions/<int:pk>/decide/",
        capital_contribution_views.capital_contribution_decide,
        name="capital_contribution_decide",
    ),
]

# Historic data import (D129) and finance insights (D130).
from ledger.historic.urls import urlpatterns as _historic  # noqa: E402

urlpatterns += _historic

# Fees and fines (D-FEES, owner 2026-12-17): every owner charge in one schedule.
from ledger import fee_views  # noqa: E402

urlpatterns += [path("fees/", fee_views.fees_and_fines, name="fees_and_fines")]
