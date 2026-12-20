from django.urls import path, re_path

from arc import neighbor_views as nv
from arc import paper_views as pv
from arc import signoff_views as sv
from arc import views

urlpatterns = [
    path("board/arc-types/", views.project_types, name="arc_project_types"),
    path("arc/", views.arc_list, name="arc_list"),
    path("arc/<int:pk>/", views.arc_detail, name="arc_detail"),
    path("arc/<int:pk>/edit/", views.arc_edit, name="arc_edit"),
    re_path(r"^arc/(?P<pk>[0-9]+)/do/(?P<action>[a-z_]+)/$", views.arc_action, name="arc_action"),
    re_path(
        r"^arc/(?P<pk>[0-9]+)/decide/(?P<kind>decision|appeal)/$",
        views.arc_decide,
        name="arc_decide",
    ),
    path("arc/<int:pk>/position/", views.arc_position, name="arc_position"),
    # D119: the township permit (owner upload; committee check).
    path("arc/<int:pk>/permit/", views.arc_permit, name="arc_permit"),
    path("arc/<int:pk>/size/", views.arc_size, name="arc_size"),
    path("arc/<int:pk>/permit/decide/", views.arc_permit_decide, name="arc_permit_decide"),
    path("arc/<int:pk>/files/", views.arc_attach, name="arc_attach"),
    path(
        "arc/<int:pk>/files/<int:file_id>/remove/",
        views.arc_file_remove,
        name="arc_file_remove",
    ),
    path("arc/<int:pk>/remind/", views.arc_remind, name="arc_remind"),
    path("arc/<int:pk>/files/<int:file_id>/", views.arc_file, name="arc_file"),
    path("arc/<int:pk>/letters/<int:decision_id>.pdf", views.arc_letter, name="arc_letter"),
    # D-ARC-ACK: an owner of the home acknowledges the approval wording; the
    # board stops reminders nobody answers; the board edits the wording.
    path(
        "arc/<int:pk>/approval/acknowledge/",
        views.arc_approval_acknowledge,
        name="arc_approval_acknowledge",
    ),
    path("arc/<int:pk>/approval/stop/", views.arc_approval_stop, name="arc_approval_stop"),
    path("board/arc-approval-wording/", views.approval_wording, name="arc_approval_wording"),
    path("arc/<int:pk>/affected/", views.arc_affected, name="arc_affected"),
    re_path(
        r"^arc/(?P<pk>[0-9]+)/signoffs/(?P<action>[a-z_]+)/$",
        sv.arc_signoff_action,
        name="arc_signoff_action",
    ),
    path("arc/<int:pk>/signoff-form.pdf", sv.arc_signoff_form, name="arc_signoff_form"),
    # 0.71.0: paper forms emailed to the association inbox.
    re_path(
        r"^arc/(?P<pk>[0-9]+)/paper/(?P<scan_id>[0-9]+)/(?P<action>confirm|keep|return)/$",
        pv.arc_paper_check,
        name="arc_paper_check",
    ),
    path(
        "arc/<int:pk>/paper/<int:scan_id>/files/<int:file_id>/",
        pv.arc_paper_file,
        name="arc_paper_file",
    ),
    path("arc/paper-application/", pv.arc_paper_application, name="arc_paper_application"),
    path("board/arc-neighbors/", sv.neighbors_page, name="arc_neighbors"),
    path("board/arc-neighbors/import/", nv.neighbor_import, name="arc_neighbor_import"),
    re_path(
        r"^board/arc-neighbors/current\.(?P<fmt>csv|xlsx)$",
        nv.neighbor_export,
        name="arc_neighbor_export",
    ),
    re_path(
        r"^board/arc-neighbors/template\.(?P<fmt>csv|xlsx)$",
        nv.neighbor_template,
        name="arc_neighbor_template",
    ),
    path(
        "board/arc-neighbors/import/<int:pk>/",
        nv.neighbor_import_detail,
        name="arc_neighbor_import_detail",
    ),
    path(
        "board/arc-neighbors/import/<int:pk>/import/",
        nv.neighbor_import_run,
        name="arc_neighbor_import_run",
    ),
    path(
        "board/arc-neighbors/import/<int:pk>/rescan/",
        nv.neighbor_import_rescan,
        name="arc_neighbor_import_rescan",
    ),
    path(
        "board/arc-neighbors/import/<int:pk>/remove/",
        nv.neighbor_import_remove,
        name="arc_neighbor_import_remove",
    ),
    path(
        "board/arc-neighbors/import/<int:pk>/file/",
        nv.neighbor_import_file,
        name="arc_neighbor_import_file",
    ),
    path("signoffs/", sv.signoffs_mine, name="signoffs_mine"),
    path("signoffs/<int:pk>/", sv.signoff_detail, name="signoff_detail"),
    path("signoffs/<int:pk>/files/<int:file_id>/", sv.signoff_file, name="signoff_file"),
    re_path(r"^s/(?P<token>[A-Za-z0-9_-]{20,100})/$", sv.signoff_link, name="signoff_link"),
    re_path(
        r"^s/(?P<token>[A-Za-z0-9_-]{20,100})/files/(?P<file_id>[0-9]+)/$",
        sv.signoff_link_file,
        name="signoff_link_file",
    ),
]
