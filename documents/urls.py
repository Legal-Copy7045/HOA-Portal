from django.urls import path, re_path

from documents import (
    add_views,
    board_letter_views,
    esign_views,
    mail_attachment_forms,
    public_verify_views,
    renewal_views,
    retention_views,
    views,
)

urlpatterns = [
    path("documents/", views.library, name="documents"),
    # D-ADD-DOC: upload anything, agree where it goes, the form opens filled in.
    path("documents/add/", add_views.add_document, name="add_document"),
    path("documents/add/<int:pk>/", add_views.added_document, name="added_document"),
    path("documents/add/<int:pk>/file/", add_views.added_file, name="added_file"),
    path("documents/add/<int:pk>/letter/", add_views.added_letter, name="added_letter"),
    path("documents/add/<int:pk>/arc/", add_views.added_arc, name="added_arc"),
    path("documents/<int:pk>/", views.detail, name="document_detail"),
    path("documents/folders/new/", views.folder_create, name="folder_create"),
    path("documents/<int:pk>/move/", views.document_move, name="document_move"),
    path(
        "committees/<int:pk>/documents/upload/",
        views.committee_upload,
        name="committee_upload",
    ),
    path("documents/<int:pk>/download/", views.download, name="document_download"),
    path(
        "documents/<int:pk>/v/<int:version>/download/",
        views.download_version,
        name="document_version_download",
    ),
    path("documents/<int:pk>/versions/", views.add_version, name="document_add_version"),
    path("documents/<int:pk>/date/", views.set_date, name="document_set_date"),
    path(
        "documents/home/<int:pk>/goes-with-home/",
        views.home_documents_save,
        name="home_documents_save",
    ),
    path(
        "documents/<int:pk>/goes-with-home/",
        views.set_transfers_with_lot,
        name="document_transfers_with_lot",
    ),
    path("documents/<int:pk>/access/", views.access_history, name="document_access"),
    path("documents/<int:pk>/compare/", views.compare, name="document_compare"),
    # Renewals (D72)
    path("renewals/", renewal_views.renewals_list, name="renewals"),
    path("renewals/policies/new/", renewal_views.policy_new, name="renewal_policy_new"),
    path("renewals/policies/<int:pk>/", renewal_views.policy_detail, name="renewal_policy"),
    # D199: upload the declarations page; read by AI when on; prefill only.
    path(
        "renewals/policies/declarations/",
        renewal_views.declarations_read,
        name="renewal_declarations_read",
    ),
    path(
        "renewals/policies/declarations/<int:pk>/file/",
        renewal_views.declarations_file,
        name="renewal_declarations_file",
    ),
    path("renewals/vendors/<int:pk>/", renewal_views.vendor_detail, name="renewal_vendor"),
    path("renewals/contracts/<int:pk>/", renewal_views.contract_detail, name="renewal_contract"),
    path("renewals/set-aside/", renewal_views.renewal_set_aside, name="renewal_set_aside"),
    path(
        "renewals/contracts/<int:pk>/decide/",
        renewal_views.contract_decide,
        name="renewal_contract_decide",
    ),
    # Records retention (D72)
    path("records/retention/", retention_views.records_retention, name="records_retention"),
    path(
        "records/retention/propose/",
        retention_views.disposal_propose,
        name="records_disposal_propose",
    ),
    path(
        "records/retention/requests/<int:pk>/decide/",
        retention_views.disposal_decide,
        name="records_disposal_decide",
    ),
    path(
        "records/retention/requests/<int:pk>/agenda/",
        retention_views.disposal_agenda,
        name="records_disposal_agenda",
    ),
    path("records/retention/holds/new/", retention_views.hold_place, name="records_hold_place"),
    path(
        "records/retention/holds/<int:pk>/release/",
        retention_views.hold_release,
        name="records_hold_release",
    ),
    # Electronic signatures (D121)
    path("signatures/", esign_views.signatures, name="signatures"),
    path("signatures/new/", esign_views.signature_new, name="signature_new"),
    path("signatures/file/", esign_views.signature_file, name="signature_file"),
    # D-ONE-PATH: a signed PDF sent on as a board letter.
    path(
        "signatures/<int:pk>/letter/", board_letter_views.signature_letter, name="signature_letter"
    ),
    # D-ESIGN-PLACE: click where each signature goes, before sending.
    path("signatures/place/<int:pk>/", esign_views.signature_place, name="signature_place"),
    path(
        "signatures/place/<int:pk>/pages/<int:number>/",
        esign_views.signature_place_page,
        name="signature_place_page",
    ),
    path(
        "signatures/place/<int:pk>/pages/<int:number>.png",
        esign_views.signature_place_picture,
        name="signature_place_picture",
    ),
    path("signatures/standing/", esign_views.signature_standing, name="signature_standing"),
    path("signatures/verify/", esign_views.signature_verify, name="signature_verify"),
    # D-VERIFY-PUBLIC: no sign-in (printed on every certificate page).
    path("verify/", public_verify_views.public_verify, name="public_verify"),
    # D-ONE-SHEET: the certificate of a genuine signing, for its code.
    path("verify/certificate/", public_verify_views.public_certificate, name="public_certificate"),
    path("signatures/sign/<int:pk>/", esign_views.signature_sign, name="signature_sign"),
    # D-ESIGN-ART: the signer's own signature picture (My profile).
    path("signatures/my-signature/", esign_views.my_signature, name="my_signature"),
    re_path(
        r"^signatures/my-signature/style/(?P<style>[a-z]{3,10})\.png$",
        esign_views.signature_style_preview,
        name="signature_style_preview",
    ),
    path(
        "signatures/my-signature/<int:pk>.png",
        esign_views.signature_picture,
        name="signature_picture",
    ),
    path("signatures/<int:pk>/", esign_views.signature_detail, name="signature_detail"),
    path("signatures/<int:pk>/action/", esign_views.signature_action, name="signature_action"),
    path(
        "signatures/<int:pk>/document/", esign_views.signature_original, name="signature_original"
    ),
    path("signatures/<int:pk>/signed/", esign_views.signature_signed, name="signature_signed"),
    path("signatures/<int:pk>/record/", esign_views.signature_record, name="signature_record"),
    # Board letters (D-LETTERS)
    path(
        "mail-attachments/<int:pk>/", mail_attachment_forms.mail_attachment, name="mail_attachment"
    ),
    path("letters/", board_letter_views.board_letters, name="board_letters"),
    path("letters/new/", board_letter_views.board_letter_new, name="board_letter_new"),
    path("letters/<int:pk>/", board_letter_views.board_letter, name="board_letter"),
    path(
        "letters/<int:pk>/change/", board_letter_views.board_letter_edit, name="board_letter_edit"
    ),
    path(
        "letters/<int:pk>/action/",
        board_letter_views.board_letter_action,
        name="board_letter_action",
    ),
    path(
        "letters/<int:pk>/preview/",
        board_letter_views.board_letter_preview,
        name="board_letter_preview",
    ),
    path(
        "letters/<int:pk>/signed/",
        board_letter_views.board_letter_signed,
        name="board_letter_signed",
    ),
    re_path(
        r"^documents/(?P<pk>[0-9]+)/(?P<action>archive|restore)/$",
        views.archive,
        name="document_archive",
    ),
]
