from django.urls import path, re_path

from operations import (
    bill_views,
    register_views,
    standing_together_views,
    standing_views,
    views,
)
from operations import finance_views as fv
from operations import inspection_views as iv
from operations import onboarding_views as ov
from operations import request_views as rv
from operations import volunteer_kinds_views as kv
from operations import volunteering_views as vv

urlpatterns = [
    # Inspections and upkeep (D-INSPECT, owner 2026-12-18).
    path("board/inspections/", iv.inspections, name="inspections"),
    path("board/inspections/records/", iv.inspection_records, name="inspection_records"),
    path("board/inspections/plans/new/", iv.inspection_plan_new, name="inspection_plan_new"),
    path("board/inspections/plans/<int:pk>/", iv.inspection_plan, name="inspection_plan"),
    path(
        "board/inspections/plans/<int:pk>/edit/",
        iv.inspection_plan_edit,
        name="inspection_plan_edit",
    ),
    re_path(
        r"^board/inspections/plans/(?P<pk>[0-9]+)/do/(?P<action>start|extra|storm|retire|restore)/$",
        iv.inspection_plan_action,
        name="inspection_plan_action",
    ),
    path("board/inspections/<int:pk>/", iv.inspection_detail, name="inspection_detail"),
    path(
        "board/inspections/<int:pk>/photos/<int:photo_id>/",
        iv.inspection_photo,
        name="inspection_photo",
    ),
    path(
        "board/inspections/<int:pk>/photos/<int:photo_id>/remove/",
        iv.inspection_photo_remove,
        name="inspection_photo_remove",
    ),
    path("board/inspections/<int:pk>/reports/", iv.inspection_report, name="inspection_report"),
    path(
        "board/inspections/<int:pk>/reports/<int:file_id>/",
        iv.inspection_report_file,
        name="inspection_report_file",
    ),
    path("board/inspections/<int:pk>/note/", iv.inspection_note, name="inspection_note"),
    re_path(
        r"^board/inspections/(?P<pk>[0-9]+)/findings/(?P<finding_id>[0-9]+)/(?P<action>work_order|close|follow_up|violation)/$",
        iv.inspection_finding_action,
        name="inspection_finding_action",
    ),
    path("board/tasks/", views.tasks, name="tasks"),
    path("board/tasks/<int:pk>/files/<int:file_id>/", views.task_file, name="task_file"),
    path("board/compliance/", views.compliance, name="compliance"),
    re_path(
        r"^board/tasks/(?P<pk>[0-9]+)/(?P<status>done|dropped)/$",
        views.task_close,
        name="task_close",
    ),
    path("requests/", rv.requests_list, name="requests"),
    path("requests/<int:pk>/", rv.request_detail, name="request_detail"),
    path("requests/<int:pk>/photos/", rv.request_attach, name="request_attach"),
    path("requests/<int:pk>/sharing/", rv.request_sharing, name="request_sharing"),
    path("requests/<int:pk>/photos/<int:file_id>/", rv.request_file, name="request_file"),
    re_path(
        r"^requests/(?P<pk>[0-9]+)/do/(?P<action>[a-z_]+)/$",
        rv.request_action,
        name="request_action",
    ),
    path("board/requests/<int:pk>/assign/", rv.request_assign, name="request_assign"),
    path("board/requests/<int:pk>/work-order/", rv.request_work_order, name="request_work_order"),
    path("finance/vendors/", fv.vendors, name="vendors"),
    path("finance/vendors/<int:pk>/", fv.vendor_detail, name="vendor_detail"),
    # Vendor onboarding (D79). The public form: the only pages besides the
    # sign-in steps that open without signing in.
    path("vendor-form/start/<str:token>/", ov.start, name="vendor_onboarding_start"),
    path("vendor-form/", ov.form, name="vendor_onboarding_form"),
    path("vendor-form/upload/", ov.upload, name="vendor_onboarding_upload"),
    path("vendor-form/submit/", ov.submit, name="vendor_onboarding_submit"),
    path("vendor-form/done/", ov.done, name="vendor_onboarding_done"),
    path("finance/vendors/onboarding/", ov.onboarding_list, name="vendor_onboarding_list"),
    path("finance/vendors/onboarding/invite/", ov.invite, name="vendor_onboarding_invite"),
    path("finance/vendors/onboarding/<int:pk>/", ov.review, name="vendor_onboarding_review"),
    re_path(
        r"^finance/vendors/onboarding/(?P<pk>[0-9]+)/do/(?P<action>[a-z_]+)/$",
        ov.action,
        name="vendor_onboarding_action",
    ),
    path(
        "finance/vendors/onboarding/<int:pk>/files/<int:file_id>/",
        ov.file,
        name="vendor_onboarding_file",
    ),
    path("finance/vendors/<int:pk>/onboarding/", ov.vendor_page, name="vendor_onboarding_vendor"),
    re_path(
        r"^finance/vendors/(?P<pk>[0-9]+)/onboarding/(?P<action>update|complete|request_w9|drop)/$",
        ov.vendor_action,
        name="vendor_onboarding_vendor_action",
    ),
    path("finance/vendors/<int:pk>/onboarding/w9/", ov.record_w9, name="vendor_onboarding_w9"),
    path("finance/vendors/<int:pk>/file.pdf", ov.vendor_file_summary, name="vendor_file_summary"),
    path("finance/vendors/requirements/", ov.requirements, name="vendor_requirements"),
    path("finance/vendors/w9-retention/", ov.w9_retention, name="vendor_w9_retention"),
    re_path(
        r"^finance/vendors/w9-retention/(?P<pk>[0-9]+)/(?P<step>propose|confirm)/$",
        ov.w9_disposal,
        name="vendor_w9_disposal",
    ),
    path("finance/work-orders/", fv.work_orders, name="work_orders"),
    path("finance/work-orders/<int:pk>/", fv.work_order_detail, name="work_order_detail"),
    path("finance/work-orders/<int:pk>/send/", fv.work_order_send, name="work_order_send"),
    path("finance/work-orders/<int:pk>/pdf/", fv.work_order_pdf, name="work_order_pdf"),
    re_path(
        r"^finance/work-orders/(?P<pk>[0-9]+)/do/(?P<action>[a-z_]+)/$",
        fv.work_order_action,
        name="work_order_action",
    ),
    path("finance/contracts/", fv.contracts, name="contracts"),
    path("finance/contracts/<int:pk>/", fv.contract_detail, name="contract_detail"),
    re_path(
        r"^finance/contracts/(?P<pk>[0-9]+)/do/(?P<action>[a-z_]+)/$",
        fv.contract_action,
        name="contract_action",
    ),
    path("settings/automations/", standing_views.automations, name="automations"),
    path(
        "settings/automations/together/",
        standing_together_views.automations_together,
        name="automations_together",
    ),
    path("finance/invoices/", fv.invoices, name="invoices"),
    path("finance/invoices/charge/", fv.charge_accept, name="charge_accept"),  # D-USE-CHARGES
    # D-BILL-READ: upload a bill, check what was read, save a draft invoice.
    path("finance/invoices/bill/", bill_views.bill_upload, name="invoice_bill_upload"),
    path("finance/invoices/bill/<int:pk>/", bill_views.bill_check, name="invoice_bill"),
    path("finance/invoices/bill/<int:pk>/file/", bill_views.bill_file, name="invoice_bill_file"),
    re_path(
        r"^finance/invoices/bill/(?P<pk>[0-9]+)/do/(?P<action>again|set_aside)/$",
        bill_views.bill_action,
        name="invoice_bill_action",
    ),
    # G-11: the Treasurer's monthly disbursement register.
    path(
        "finance/disbursement-register/",
        register_views.disbursement_register,
        name="treasurer_register",
    ),
    path("finance/invoices/<int:pk>/", fv.invoice_detail, name="invoice_detail"),
    re_path(
        r"^finance/invoices/(?P<pk>[0-9]+)/do/(?P<action>[a-z_]+)/$",
        fv.invoice_action,
        name="invoice_action",
    ),
    path("finance/invoices/<int:pk>/files/<int:file_id>/", fv.invoice_file, name="invoice_file"),
    path(
        "finance/work-orders/<int:pk>/files/<int:file_id>/",
        fv.work_order_file,
        name="work_order_file",
    ),
]

# Finance options (D83 capital projects, D85 insurance claims), each an
# optional feature (core.features).
from operations import finance_option_views as fov  # noqa: E402

urlpatterns += [
    path("maintenance/projects/", fov.capital_projects, name="capital_projects"),
    path(
        "maintenance/projects/<int:pk>/", fov.capital_project_detail, name="capital_project_detail"
    ),
    path(
        "maintenance/projects/<int:pk>/files/<int:file_id>/",
        fov.capital_project_file,
        name="capital_project_file",
    ),
    path("projects/", fov.community_projects, name="community_projects"),
    path("maintenance/insurance-claims/", fov.insurance_claims, name="insurance_claims"),
    path(
        "maintenance/insurance-claims/<int:pk>/",
        fov.insurance_claim_detail,
        name="insurance_claim_detail",
    ),
    path(
        "maintenance/insurance-claims/<int:pk>/files/<int:file_id>/",
        fov.insurance_claim_file,
        name="insurance_claim_file",
    ),
]

# Expense reimbursements and vendor checks (D77).
from operations import payout_views as pv  # noqa: E402

urlpatterns += [
    path("reimbursements/", pv.reimbursements, name="reimbursements"),
    path("reimbursements/new/", pv.reimbursement_new, name="reimbursement_new"),
    path("reimbursements/<int:pk>/", pv.reimbursement_detail, name="reimbursement_detail"),
    re_path(
        r"^reimbursements/(?P<pk>[0-9]+)/do/(?P<action>[a-z]+)/$",
        pv.reimbursement_action,
        name="reimbursement_action",
    ),
    path(
        "reimbursements/requests/<int:pk>/",
        pv.reimbursement_request,
        name="reimbursement_request",
    ),
    re_path(
        r"^reimbursements/requests/(?P<pk>[0-9]+)/do/(?P<action>[a-z]+)/$",
        pv.reimbursement_request_action,
        name="reimbursement_request_action",
    ),
    path(
        "reimbursements/<int:pk>/receipts/<int:file_id>/",
        pv.reimbursement_file,
        name="reimbursement_file",
    ),
    path("finance/checks/", pv.vendor_checks, name="vendor_checks"),
    path("finance/checks/print.pdf", pv.vendor_checks_pdf, name="vendor_checks_pdf"),
    re_path(
        r"^finance/checks/(?P<pk>[0-9]+)/do/(?P<action>[a-z]+)/$",
        pv.vendor_check_action,
        name="vendor_check_action",
    ),
    # Volunteering (D-VOLUNTEER, owner 2026-12-18, optional feature "volunteering").
    path("volunteer/", vv.volunteer, name="volunteer"),
    path("volunteer/terms/", vv.volunteer_terms, name="volunteer_terms"),
    path("volunteer/<int:pk>/", vv.volunteer_activity, name="volunteer_activity"),
    path("volunteer/<int:pk>/backup/", vv.volunteer_backup, name="volunteer_backup"),
    path("volunteer/turns/<int:pk>/", vv.volunteer_turn, name="volunteer_turn"),
    path("volunteer/turns/<int:pk>/take/", vv.volunteer_take, name="volunteer_take"),
    path("volunteer/turns/<int:pk>/done/", vv.volunteer_done, name="volunteer_done"),
    path("volunteer/turns/<int:pk>/back-out/", vv.volunteer_back_out, name="volunteer_back_out"),
    path("volunteer/turns/<int:pk>/swap/", vv.volunteer_swap_ask, name="volunteer_swap_ask"),
    path("volunteer/turns/<int:pk>/calendar.ics", vv.volunteer_turn_ics, name="volunteer_turn_ics"),
    path("volunteer/swaps/<int:pk>/", vv.volunteer_swap, name="volunteer_swap"),
    path(
        "volunteer/swaps/<int:pk>/answer/", vv.volunteer_swap_answer, name="volunteer_swap_answer"
    ),
    path("volunteer/swaps/<int:pk>/take/", vv.volunteer_offer_take, name="volunteer_offer_take"),
    path(
        "volunteer/swaps/<int:pk>/withdraw/",
        vv.volunteer_swap_withdraw,
        name="volunteer_swap_withdraw",
    ),
    path(
        "volunteer/done/<int:pk>/photos/<int:file_id>/",
        vv.volunteer_photo,
        name="volunteer_photo",
    ),
    path("board/volunteering/", vv.volunteer_board, name="volunteer_board"),
    path("board/volunteering/new/", vv.volunteer_new, name="volunteer_new"),
    path("board/volunteering/terms/", vv.volunteer_terms_adopt, name="volunteer_terms_adopt"),
    path("board/volunteering/<int:pk>/", vv.volunteer_manage, name="volunteer_manage"),
    path("board/volunteering/<int:pk>/edit/", vv.volunteer_edit, name="volunteer_edit"),
    path("board/volunteering/<int:pk>/state/", vv.volunteer_state, name="volunteer_state"),
    path("board/volunteering/turns/<int:pk>/assign/", vv.volunteer_assign, name="volunteer_assign"),
    # Shifts on a set date and help when needed (D-VOLUNTEER-KINDS, owner 2026-12-22).
    path("volunteer/shifts/<int:pk>/join/", kv.volunteer_shift_join, name="volunteer_shift_join"),
    path(
        "volunteer/shifts/<int:pk>/leave/", kv.volunteer_shift_leave, name="volunteer_shift_leave"
    ),
    path(
        "volunteer/shifts/<int:pk>/calendar.ics", kv.volunteer_shift_ics, name="volunteer_shift_ics"
    ),
    path("volunteer/calls/<int:pk>/", kv.volunteer_call, name="volunteer_call"),
    path(
        "volunteer/calls/<int:pk>/answer/", kv.volunteer_call_answer, name="volunteer_call_answer"
    ),
    path("volunteer/calls/<int:pk>/done/", kv.volunteer_call_done, name="volunteer_call_done"),
    path(
        "volunteer/work/<int:pk>/photos/<int:file_id>/",
        kv.volunteer_work_photo,
        name="volunteer_work_photo",
    ),
    path(
        "board/volunteering/<int:pk>/shifts/new/",
        kv.volunteer_shift_new,
        name="volunteer_shift_new",
    ),
    path(
        "board/volunteering/shifts/<int:pk>/", kv.volunteer_shift_edit, name="volunteer_shift_edit"
    ),
    path(
        "board/volunteering/shifts/<int:pk>/cancel/",
        kv.volunteer_shift_cancel,
        name="volunteer_shift_cancel",
    ),
    path(
        "board/volunteering/shifts/<int:pk>/person/",
        kv.volunteer_shift_person,
        name="volunteer_shift_person",
    ),
    path(
        "board/volunteering/shifts/<int:pk>/record/",
        kv.volunteer_shift_record,
        name="volunteer_shift_record",
    ),
    path("board/volunteering/<int:pk>/ask/", kv.volunteer_ask, name="volunteer_ask"),
    path(
        "board/volunteering/calls/<int:pk>/cancel/",
        kv.volunteer_call_cancel,
        name="volunteer_call_cancel",
    ),
]
