from django.urls import path, re_path

from ledger import insights_views
from ledger.historic import views

urlpatterns = [
    # Historic data import (D129).
    path("finance/historic/", views.historic_import, name="historic_import"),
    path("finance/historic/how-to/", views.historic_howto, name="historic_howto"),
    re_path(
        r"^finance/historic/template\.(?P<fmt>zip|xlsx)$",
        views.historic_template,
        name="historic_template",
    ),
    path("finance/historic/<int:pk>/", views.historic_upload, name="historic_upload"),
    path(
        "finance/historic/<int:pk>/do/", views.historic_upload_action, name="historic_upload_action"
    ),
    path(
        "finance/historic/<int:pk>/file/", views.historic_upload_file, name="historic_upload_file"
    ),
    path(
        "finance/historic/corrections/<int:pk>/",
        views.historic_correction_decide,
        name="historic_correction_decide",
    ),
    path("finance/historic/lines/", views.historic_lines, name="historic_lines"),
    # Finance insights (D130).
    path("community/money/", insights_views.money_stands, name="money_stands"),
    path("finance/insights/", insights_views.finance_insights, name="finance_insights"),
    path(
        "finance/insights/flag/", insights_views.finance_insights_flag, name="finance_insights_flag"
    ),
]
