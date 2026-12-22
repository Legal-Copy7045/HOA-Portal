from django.urls import path

from payments import guest_views, views

urlpatterns = [
    # Statement pay codes (D-PAY-CODE, feature statement_pay_codes): paying a
    # home's amount due without signing in. Anonymous, like the sign-in steps.
    path("pay/", guest_views.pay_code, name="pay_code"),
    path("pay/code/<str:code>/", guest_views.pay_code_open, name="pay_code_open"),
    path("pay/home/", guest_views.pay_guest, name="pay_guest"),
    path("pay/home/<int:pk>/return/", guest_views.pay_guest_return, name="pay_guest_return"),
    path("pay/home/account/", guest_views.pay_guest_account, name="pay_guest_account"),
    path("my-account/pay/", views.pay_start, name="pay_start"),
    path("my-account/<int:lot_id>/pay/", views.pay_online, name="pay_online"),
    path("my-account/<int:lot_id>/pay/checkout/", views.pay_checkout, name="pay_checkout"),
    path("my-account/payments/<int:pk>/return/", views.pay_return, name="pay_return"),
    # Saved bank (D-SAVED-BANK): pay from it (confirm step, then the debit)
    # and remove it. POST only.
    path(
        "my-account/<int:lot_id>/pay/saved-bank/",
        views.pay_saved_bank,
        name="pay_saved_bank",
    ),
    path(
        "my-account/<int:lot_id>/saved-bank/remove/",
        views.saved_bank_remove,
        name="saved_bank_remove",
    ),
    path("my-account/payments/<int:pk>/receipt.pdf", views.payment_receipt, name="payment_receipt"),
    path("my-account/refunds/<int:pk>/receipt.pdf", views.refund_receipt, name="refund_receipt"),
    path("finance/online-payments/", views.online_payments, name="online_payments"),
    path(
        "finance/online-payments/items/<int:pk>/done/",
        views.payment_alert_resolve,
        name="payment_alert_resolve",
    ),
    # Explain and close a Stripe difference (D-STRIPE-CLOSE): POST only.
    path(
        "finance/online-payments/differences/close/",
        views.stripe_difference_propose,
        name="stripe_difference_propose",
    ),
    path(
        "finance/online-payments/differences/<int:pk>/decide/",
        views.stripe_difference_decide,
        name="stripe_difference_decide",
    ),
    # Refund requests (D-REFUND-REQUEST): ask, decide (POST), the Stripe steps.
    path(
        "finance/online-payments/<int:pk>/refund/",
        views.refund_request_new,
        name="refund_request_new",
    ),
    path(
        "finance/online-payments/refunds/<int:pk>/",
        views.refund_request,
        name="refund_request",
    ),
    path(
        "finance/online-payments/refunds/<int:pk>/decide/",
        views.refund_request_decide,
        name="refund_request_decide",
    ),
    # Automatic payments (D46)
    path("my-account/<int:lot_id>/autopay/", views.autopay, name="autopay"),
    path("my-account/<int:lot_id>/autopay/start/", views.autopay_start, name="autopay_start"),
    path("my-account/<int:lot_id>/autopay/cancel/", views.autopay_cancel, name="autopay_cancel"),
    path("my-account/autopay/<int:pk>/return/", views.autopay_return, name="autopay_return"),
    # D47: schedule (monthly / once a year) and the board's review
    path(
        "my-account/<int:lot_id>/autopay/schedule/",
        views.autopay_schedule,
        name="autopay_schedule",
    ),
    path(
        "my-account/<int:lot_id>/autopay/installments/",
        views.autopay_installments,
        name="autopay_installments",
    ),
    path(
        "finance/online-payments/autopay-reviews/<int:pk>/",
        views.autopay_review,
        name="autopay_review",
    ),
    # G6 (go-live plan): pause or resume every automatic payment.
    path(
        "finance/online-payments/autopay-pause/",
        views.autopay_pause_all,
        name="autopay_pause_all",
    ),
]
