"""Community vendor review pages (D140, optional feature "vendor_reviews").

Everything is fetched through each model's ``for_user`` (out of scope is 404)
and changed only through ``community.vendor_reviews``. Review text is always
auto-escaped and shown with line breaks only.
"""

from __future__ import annotations

import datetime

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from community import vendor_review_photos as photos
from community import vendor_reviews as svc
from community.models import (
    CommunityVendor,
    ReviewPhoto,
    ReviewRevision,
    VendorReview,
    VendorTrade,
)
from community.models_vendor_reviews import (
    DECISION_REASON_MAX,
    REPORT_REASON_MAX,
    REVIEW_TEXT_MAX,
)
from core import conflicts, lists, phones, policy
from core.scoping import system_access
from documents import attachments

State = VendorReview.State
MONTHS = [(i, datetime.date(2000, i, 1).strftime("%B")) for i in range(1, 13)]


# --- Forms ---


class ReviewForm(forms.Form):
    rating = forms.TypedChoiceField(
        label="Rating",
        coerce=int,
        choices=[
            (5, "5 - Excellent"),
            (4, "4 - Good"),
            (3, "3 - Fair"),
            (2, "2 - Poor"),
            (1, "1 - Bad"),
        ],
        widget=forms.RadioSelect,
    )
    work_kind = forms.CharField(
        label="What work did they do?",
        max_length=120,
        help_text="For example: replaced a water heater.",
    )
    work_month = forms.TypedChoiceField(label="Month of the work", coerce=int, choices=MONTHS)
    work_year = forms.IntegerField(label="Year of the work", min_value=1990, max_value=2200)
    cost_band = forms.ChoiceField(
        label="Roughly what did it cost? (optional)",
        choices=ReviewRevision.CostBand.choices,
        required=False,
    )
    text = forms.CharField(
        label="Your review",
        max_length=REVIEW_TEXT_MAX,
        widget=forms.Textarea(attrs={"rows": 6, "maxlength": REVIEW_TEXT_MAX}),
        help_text=f"Plain text, up to {REVIEW_TEXT_MAX:,} characters.",
    )
    hire_again = forms.TypedChoiceField(
        label="Would you hire them again?",
        coerce=lambda v: v == "yes",
        choices=[("yes", "Yes"), ("no", "No")],
        widget=forms.RadioSelect,
    )
    show_identity = forms.BooleanField(
        label="Show my name and street with this review (otherwise it says “A homeowner”)",
        required=False,
    )
    lot = forms.ChoiceField(label="From which home", required=False)
    photo = forms.FileField(
        label="A photo of the work (optional)",
        required=False,
        widget=forms.ClearableFileInput(
            attrs={"accept": "image/jpeg,image/png,image/heic,image/heif,image/webp"}
        ),
        help_text="JPEG, PNG, HEIC or WebP, up to 10 MB. Location and camera details are removed. "
        "The board checks every photo before it shows.",
    )
    photo_caption = forms.CharField(
        # A short label, so it never wraps and drops its box below the photo's (0.110 walk).
        label="What the photo shows (optional)",
        help_text="Read aloud to people who cannot see the photo.",
        max_length=120,
        required=False,
    )

    def __init__(self, *args, lots=(), **kwargs):
        super().__init__(*args, **kwargs)
        today = timezone.localdate()
        self.fields["work_year"].widget.attrs.update(
            {"inputmode": "numeric", "min": today.year - 15, "max": today.year}
        )
        self.lots = list(lots)
        if len(self.lots) > 1:
            self.fields["lot"].choices = [(lot.pk, lot.label) for lot in self.lots]
            self.fields["lot"].required = True
        else:
            del self.fields["lot"]

    def chosen_lot(self):
        if "lot" not in self.fields:
            return self.lots[0] if self.lots else None
        pk = int(self.cleaned_data["lot"])
        return next((lot for lot in self.lots if lot.pk == pk), None)

    def review_kwargs(self) -> dict:
        d = self.cleaned_data
        try:
            worked_on = datetime.date(d["work_year"], d["work_month"], 1)
        except ValueError as exc:  # pragma: no cover - field limits make this unreachable
            raise svc.ReviewError("Check the month and year of the work.") from exc
        return {
            "rating": d["rating"],
            "work_kind": d["work_kind"],
            "worked_on": worked_on,
            "cost_band": d.get("cost_band") or "",
            "text": d["text"],
            "hire_again": d["hire_again"],
            "show_identity": d.get("show_identity", False),
        }


class NewVendorForm(forms.Form):
    name = forms.CharField(label="Business name", max_length=120)
    trade = forms.ModelChoiceField(label="Trade", queryset=VendorTrade.objects.none())
    phone = phones.form_field("Business phone (optional)")
    website = forms.CharField(label="Website (optional)", max_length=200, required=False)
    service_area = forms.CharField(label="Service area (optional)", max_length=120, required=False)
    confirm_new = forms.BooleanField(required=False, widget=forms.HiddenInput)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["trade"].queryset = VendorTrade.objects.filter(active=True)

    def clean_website(self):
        try:
            return svc.clean_website(self.cleaned_data["website"])
        except svc.ReviewError as exc:
            raise forms.ValidationError(str(exc)) from exc


class VendorEditForm(NewVendorForm):
    association_vendor = forms.ModelChoiceField(
        label="Also one of the association's vendors (board only)",
        queryset=None,
        required=False,
        empty_label="Not linked",
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        del self.fields["confirm_new"]
        from operations.models import Vendor

        with system_access("vendor link choices (board)"):
            self.fields["association_vendor"].queryset = Vendor.objects.filter(active=True)
        # A retired trade stays selectable for a business already under it.
        if self.initial.get("trade"):
            self.fields["trade"].queryset = VendorTrade.objects.filter(active=True) | (
                VendorTrade.objects.filter(pk=self.initial["trade"])
            )


class DirectoryFilter(forms.Form):
    q = forms.CharField(required=False, max_length=80)
    trade = forms.ModelChoiceField(queryset=VendorTrade.objects.all(), required=False)
    rating = forms.TypedChoiceField(
        required=False,
        coerce=int,
        empty_value=None,
        choices=[("", "Any rating"), (4, "4 and up"), (3, "3 and up"), (2, "2 and up")],
    )


def _gate(request, permission="vendor_review.view"):
    policy.require(request.user, permission)


def _board_context(user) -> dict:
    return {
        "is_staff": svc.is_staff_view(user),
        "can_moderate": policy.can(user, "vendor_review.moderate"),
    }


# --- The list, a vendor, search ---


@login_required
def vendor_reviews(request):
    _gate(request)
    f = DirectoryFilter(request.GET)
    f.is_valid()
    data = f.cleaned_data if f.is_valid() else {}
    vendors = svc.directory(
        request.user,
        q=data.get("q", ""),
        trade=data["trade"].pk if data.get("trade") else None,
        rating=data.get("rating"),
    )
    page = lists.paginate(request, vendors, svc.PAGE_SIZE)
    return render(
        request,
        "community/vendor_reviews.html",
        {
            "page": page,
            "vendors": page.object_list,
            "form": f,
            "trades": VendorTrade.objects.all(),
            "can_write": policy.can(request.user, "vendor_review.write"),
            "has_mine": svc.my_reviews(request.user).exists(),
            "filtered": bool(
                request.GET.get("q") or request.GET.get("trade") or request.GET.get("rating")
            ),
            **_board_context(request.user),
        },
    )


@login_required
@require_GET
def vendor_review_suggest(request):
    """Type-ahead rows (name and trade, public business information); never logged."""
    _gate(request)
    response = JsonResponse({"results": svc.suggestions(request.user, request.GET.get("q", ""))})
    response["Cache-Control"] = "no-store"
    return response


@login_required
def vendor_review_vendor(request, pk):
    _gate(request)
    with system_access("vendor page: merged entries redirect"):
        entry = CommunityVendor.objects.filter(pk=pk).first()
    if entry is not None and entry.merged_into_id:
        return redirect("vendor_review_vendor", pk=entry.survivor().pk)
    vendor = svc.vendor_with_stats(request.user, pk)
    if vendor is None:
        raise Http404
    reviews = list(svc.public_reviews(vendor, request.user))
    rows = [
        {
            "review": r,
            "rev": r.shown_revision,
            "writer": svc.writer_label(r, request.user),
            "mine": r.author_id == request.user.pk,
            "photos": photos.shown_photos(r, request.user),
        }
        for r in reviews
    ]
    waiting = (
        svc.my_reviews(request.user).filter(vendor=vendor).exclude(state=State.APPROVED)[:3]
        if policy.can(request.user, "vendor_review.write")
        else []
    )
    return render(
        request,
        "community/vendor_review_vendor.html",
        {
            "vendor": vendor,
            "rows": rows,
            "aliases": svc.aliases(vendor),
            "can_write": policy.can(request.user, "vendor_review.write"),
            "can_report": policy.can(request.user, "vendor_review.report"),
            "can_manage": policy.can(request.user, "vendor_review.manage"),
            "can_merge": policy.can(request.user, "vendor_review.merge"),
            "merged_entries": svc.merged_entries(vendor, request.user)
            if svc.is_staff_view(request.user)
            else [],
            "report_max": REPORT_REASON_MAX,
            "waiting": waiting,
            **_board_context(request.user),
        },
    )


# --- Writing ---


@login_required
def vendor_review_write(request):
    policy.require(request.user, "vendor_review.write")
    user = request.user
    lots = svc.writer_lots(user)
    vendor = None
    vendor_pk = request.GET.get("vendor") or request.POST.get("vendor")
    if vendor_pk:
        if not str(vendor_pk).isdigit():
            raise Http404
        vendor = get_object_or_404(
            CommunityVendor.objects.for_user(user).select_related("trade"),
            pk=int(vendor_pk),
            merged_into__isnull=True,
        )
    new = bool(request.GET.get("new") or request.POST.get("new")) and vendor is None
    q = svc._one_line(request.GET.get("q", ""), 80)

    # Step 1: find the business first, so a duplicate is less likely.
    if vendor is None and not new:
        matches = list(svc.directory(user, q=q)[:12]) if q else []
        return render(
            request,
            "community/vendor_review_write.html",
            {
                "step": "find",
                "q": q,
                "matches": matches,
                "suggest_url": reverse("vendor_review_suggest"),
            },
        )

    review_form = ReviewForm(request.POST or None, request.FILES or None, lots=lots)
    vendor_form = NewVendorForm(request.POST or None, initial={"name": q}) if new else None
    if new and request.method != "POST" and request.GET.get("name"):
        vendor_form = NewVendorForm(initial={"name": svc._one_line(request.GET["name"], 120)})
    did_you_mean: list[CommunityVendor] = []
    if request.method == "POST":
        ok = review_form.is_valid()
        if vendor_form is not None:
            ok = vendor_form.is_valid() and ok
        if ok and vendor_form is not None and not vendor_form.cleaned_data["confirm_new"]:
            did_you_mean = svc.similar_vendors(user, vendor_form.cleaned_data["name"])
            if did_you_mean:
                ok = False
        if ok:
            try:
                review = svc.submit_review(
                    actor=user,
                    vendor=vendor,
                    new_vendor=(
                        {
                            k: vendor_form.cleaned_data[k]
                            for k in ("name", "trade", "phone", "website", "service_area")
                        }
                        if vendor_form is not None
                        else None
                    ),
                    lot=review_form.chosen_lot(),
                    request=request,
                    **review_form.review_kwargs(),
                )
            except svc.ReviewError as exc:
                review_form.add_error(None, str(exc))
            else:
                messages.success(
                    request, "Thank you. The board will check your review before it shows."
                )
                _add_form_photo(request, review, review_form)
                return redirect("vendor_review_mine")
    return render(
        request,
        "community/vendor_review_write.html",
        {
            "step": "form",
            "vendor": vendor,
            "form": review_form,
            "vendor_form": vendor_form,
            "did_you_mean": did_you_mean,
            "new": new,
            "no_home": not lots,
        },
    )


def _add_form_photo(request, review, form) -> None:
    """The optional photo of the write and change forms: the review is already
    sent, so a refused photo is said on My reviews and the review stands."""
    uploaded = form.cleaned_data.get("photo")
    if not uploaded:
        return
    try:
        photos.add_photo(
            actor=request.user,
            review=review,
            uploaded=uploaded,
            caption=form.cleaned_data.get("photo_caption", ""),
            request=request,
        )
    except (photos.PhotoError, svc.ReviewError) as exc:
        messages.error(request, f"Your review was sent, but the photo was not added: {exc}")


def _own_review(request, pk) -> VendorReview:
    return get_object_or_404(
        VendorReview.objects.for_user(request.user).select_related("vendor", "latest_revision"),
        pk=pk,
        author=request.user,
    )


@login_required
def vendor_review_edit(request, pk):
    policy.require(request.user, "vendor_review.write")
    review = _own_review(request, pk)
    rev = review.latest_revision
    initial = {
        "rating": rev.rating,
        "work_kind": rev.work_kind,
        "work_month": rev.worked_on.month,
        "work_year": rev.worked_on.year,
        "cost_band": rev.cost_band,
        "text": rev.text,
        "hire_again": "yes" if rev.hire_again else "no",
        "show_identity": rev.show_identity,
    }
    lots = svc.writer_lots(request.user)
    form = ReviewForm(request.POST or None, request.FILES or None, initial=initial, lots=lots)
    if request.method == "POST" and form.is_valid():
        try:
            svc.edit_review(
                actor=request.user, review=review, request=request, **form.review_kwargs()
            )
        except svc.ReviewError as exc:
            form.add_error(None, str(exc))
        else:
            messages.success(request, "Saved. The board will check the change before it shows.")
            _add_form_photo(request, review, form)
            return redirect("vendor_review_mine")
    return render(
        request,
        "community/vendor_review_write.html",
        {"step": "form", "vendor": review.vendor, "form": form, "editing": review},
    )


@login_required
@require_POST
def vendor_review_action(request, pk, action):
    policy.require(request.user, "vendor_review.view")
    review = _own_review(request, pk)
    if action != "withdraw":
        raise Http404
    try:
        svc.withdraw(actor=request.user, review=review, request=request)
    except svc.ReviewError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "Your review is withdrawn. It no longer shows to anyone.")
    return redirect("vendor_review_mine")


@login_required
@require_POST
def vendor_review_report(request, pk):
    policy.require(request.user, "vendor_review.report")
    review = get_object_or_404(
        VendorReview.objects.for_user(request.user), pk=pk, state=State.APPROVED
    )
    try:
        svc.report(
            actor=request.user,
            review=review,
            reason=request.POST.get("reason", ""),
            request=request,
        )
    except svc.ReviewError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(
            request, "Thank you. The board will look at it. The review stays up until they decide."
        )
    return redirect("vendor_review_vendor", pk=review.vendor_id)


@login_required
def vendor_review_mine(request):
    policy.require(request.user, "vendor_review.view")
    rows = []
    for review in svc.my_reviews(request.user):
        decision = svc.decision_of(review.latest_revision, request.user)
        rows.append(
            {
                "review": review,
                "rev": review.latest_revision,
                "decision": decision,
                "edit_waiting": review.edit_waiting,
                "hidden_reason": svc.hidden_reason(review) if review.state == State.HIDDEN else "",
                "can_edit": review.state in (State.PENDING, State.APPROVED, State.DECLINED)
                and policy.can(request.user, "vendor_review.write"),
                "can_withdraw": review.state not in (State.WITHDRAWN, State.HIDDEN),
                "photos": photos.photos_of(review, request.user),
                "room": photos.room_left(review),
                "can_photo": review.state in (State.PENDING, State.APPROVED)
                and photos.room_left(review) > 0
                and policy.can(request.user, "vendor_review.write"),
            }
        )
    return render(
        request,
        "community/vendor_review_mine.html",
        {"rows": rows, "can_write": policy.can(request.user, "vendor_review.write")},
    )


# --- The board ---


@login_required
def vendor_review_moderation(request):
    policy.require(request.user, "vendor_review.queue")
    user = request.user
    can_moderate = policy.can(user, "vendor_review.moderate")
    cards = []
    for review in svc.awaiting_decision(user):
        own = conflicts.own_matter(user, review)
        cards.append(
            {
                "review": review,
                "rev": review.latest_revision,
                "shown": review.shown_revision,
                "writer": svc.writer_label(review, user),
                "new_business": svc.is_new_business(review),
                "text_waiting": svc.text_waiting(review),
                "photos": photos.pending_photos(review, user),
                "own": own,
                "own_note": conflicts.note_for(review, user) if own else "",
            }
        )
    reports = []
    for review in svc.open_reports(user):
        own = conflicts.own_matter(user, review)
        reports.append(
            {
                "review": review,
                "rev": review.shown_revision,
                "writer": svc.writer_label(review, user),
                "photos": photos.shown_photos(review, user),
                "reports": list(svc.reports_for(review, user)),
                "own": own,
                "own_note": conflicts.note_for(review, user) if own else "",
            }
        )
    return render(
        request,
        "community/vendor_review_moderation.html",
        {
            "cards": cards,
            "reports": reports,
            "can_moderate": can_moderate,
            "can_merge": policy.can(user, "vendor_review.merge"),
            "can_manage": policy.can(user, "vendor_review.manage"),
            "trades": VendorTrade.objects.all(),
            "reason_max": DECISION_REASON_MAX,
        },
    )


@login_required
@require_POST
def vendor_review_decide(request, pk, action):
    policy.require(request.user, "vendor_review.moderate")
    review = get_object_or_404(VendorReview.objects.for_user(request.user), pk=pk)
    reason = request.POST.get("reason", "")
    try:
        if action in ("approve", "decline"):
            if not request.POST.get("version"):  # a page from before the versions (0.174)
                raise svc.ReviewError(svc.OLD_PAGE)
            svc.decide(
                actor=request.user,
                review=review,
                approve=action == "approve",
                reason=reason,
                request=request,
                seen=request.POST.get("version", "")[:40],
            )
            messages.success(
                request,
                "Approved. It now shows."
                if action == "approve"
                else "Declined. The writer is told why.",
            )
        elif action in ("keep", "hide"):
            svc.decide_reports(
                actor=request.user,
                review=review,
                hide=action == "hide",
                reason=reason,
                request=request,
                seen=request.POST.getlist("report"),
            )
            messages.success(
                request, "Hidden. The writer is told why." if action == "hide" else "Kept visible."
            )
        else:
            raise Http404
    except (svc.ReviewError, conflicts.OwnMatterError) as exc:
        messages.error(request, str(exc))
    return redirect("vendor_review_moderation")


@login_required
def vendor_review_merge(request):
    policy.require(request.user, "vendor_review.queue")
    user = request.user
    can_merge = policy.can(user, "vendor_review.merge")
    entries = list(svc.mergeable_vendors(user))
    if request.method == "POST":
        policy.require(user, "vendor_review.merge")
        ids = [int(i) for i in request.POST.getlist("entries") if i.isdigit()]
        survivor_id = request.POST.get("survivor", "")
        confirmed = request.POST.get("confirm") == "yes"
        by_id = {e.pk: e for e in entries}
        try:
            if not confirmed:
                raise svc.ReviewError("Check the box to confirm. Merging is recorded for good.")
            if not survivor_id.isdigit() or int(survivor_id) not in by_id:
                raise svc.ReviewError("Choose which entry survives.")
            chosen = [by_id[i] for i in ids if i in by_id]
            row = svc.merge(
                actor=user,
                survivor=by_id[int(survivor_id)],
                entries=chosen,
                reason=request.POST.get("reason", ""),
                request=request,
            )
        except svc.ReviewError as exc:
            messages.error(request, str(exc))
        else:
            messages.success(
                request,
                f"Merged. {row.reviews_moved} review{'s' if row.reviews_moved != 1 else ''} moved; "
                "the old names still find it.",
            )
            return redirect("vendor_review_merge")
    return render(
        request,
        "community/vendor_review_merge.html",
        {
            "entries": entries,
            "can_merge": can_merge,
            "history": svc.merge_history(user),
            "merged": [
                (e, e.merged_into)
                for e in CommunityVendor.objects.for_user(user)
                .filter(merged_into__isnull=False)
                .select_related("merged_into")
                .order_by("merged_into__name", "name")
            ],
            "reason_max": DECISION_REASON_MAX,
        },
    )


@login_required
@require_POST
def vendor_review_merge_undo(request, pk):
    policy.require(request.user, "vendor_review.merge")
    entry = get_object_or_404(CommunityVendor.objects.for_user(request.user), pk=pk)
    try:
        row = svc.unmerge(
            actor=request.user, vendor=entry, reason=request.POST.get("reason", ""), request=request
        )
    except svc.ReviewError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, f"Split back out. {row.reviews_moved} reviews went back to it.")
    return redirect("vendor_review_merge")


@login_required
def vendor_review_vendor_edit(request, pk):
    policy.require(request.user, "vendor_review.manage")
    vendor = get_object_or_404(CommunityVendor.objects.for_user(request.user), pk=pk)
    initial = {
        "name": vendor.name,
        "trade": vendor.trade_id,
        "phone": vendor.phone,
        "website": vendor.website,
        "service_area": vendor.service_area,
        "association_vendor": vendor.association_vendor_id,
    }
    form = VendorEditForm(request.POST or None, initial=initial)
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        try:
            svc.edit_vendor(
                actor=request.user,
                vendor=vendor,
                name=d["name"],
                trade=d["trade"],
                phone=d["phone"],
                website=d["website"],
                service_area=d["service_area"],
                association_vendor=d["association_vendor"],
                request=request,
            )
        except svc.ReviewError as exc:
            form.add_error(None, str(exc))
        else:
            messages.success(request, "Saved.")
            return redirect("vendor_review_vendor", pk=vendor.pk)
    return render(
        request, "community/vendor_review_vendor_edit.html", {"form": form, "vendor": vendor}
    )


@login_required
@require_POST
def vendor_review_trade(request):
    policy.require(request.user, "vendor_review.manage")
    trade = None
    if request.POST.get("trade", "").isdigit():
        trade = get_object_or_404(VendorTrade, pk=int(request.POST["trade"]))
    name = request.POST.get("name", "")
    active = True if trade is None else request.POST.get("active") == "on"
    try:
        svc.save_trade(actor=request.user, trade=trade, name=name, active=active, request=request)
    except svc.ReviewError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "Trades saved.")
    return redirect("vendor_review_moderation")


# --- Photos ---


@login_required
@require_GET
def vendor_review_photo(request, pk):
    """The picture itself (``?view=thumb`` for the thumbnail), streamed through
    the app only after the same check as the review; never a public or signed
    URL. Anonymous visitors are sent to sign in."""
    policy.require(request.user, "vendor_review.view")
    photo = get_object_or_404(ReviewPhoto.objects.for_user(request.user), pk=pk)
    if request.GET.get("view") == "page":
        # WP-001: the full-size photo on a page that fits it to the screen.
        if photos.file_of(photo, photos.FULL) is None:
            raise Http404
        review = photo.review
        return render(
            request,
            "community/vendor_review_photo.html",
            {
                "photo": photo,
                "src": reverse("vendor_review_photo", args=[photo.pk]),
                "back": reverse("vendor_review_vendor", args=[review.vendor_id]),
            },
        )
    label = photos.THUMB if request.GET.get("view") == "thumb" else photos.FULL
    att = photos.file_of(photo, label)
    if att is None:
        raise Http404
    return attachments.serve(request, photo, att.pk, inline=True)


@login_required
@require_POST
def vendor_review_photo_add(request, pk):
    policy.require(request.user, "vendor_review.write")
    review = _own_review(request, pk)
    uploaded = request.FILES.get("photo")
    try:
        if uploaded is None:
            raise photos.PhotoError("Choose a photo to add.")
        photos.add_photo(
            actor=request.user,
            review=review,
            uploaded=uploaded,
            caption=request.POST.get("caption", ""),
            request=request,
        )
    except svc.ReviewError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "Photo added. The board will check it before it shows.")
    return redirect("vendor_review_mine")


@login_required
@require_POST
def vendor_review_photo_remove(request, pk):
    policy.require(request.user, "vendor_review.view")
    photo = get_object_or_404(
        ReviewPhoto.objects.for_user(request.user).select_related("review"),
        pk=pk,
        review__author=request.user,
    )
    try:
        photos.remove_photo(actor=request.user, photo=photo, request=request)
    except svc.ReviewError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "Photo removed.")
    return redirect("vendor_review_mine")


@login_required
@require_POST
def vendor_review_photo_decide(request, pk, action):
    policy.require(request.user, "vendor_review.moderate")
    photo = get_object_or_404(ReviewPhoto.objects.for_user(request.user), pk=pk)
    try:
        photos.decide_photo(
            actor=request.user,
            photo=photo,
            approve=action == "approve",
            reason=request.POST.get("reason", ""),
            request=request,
        )
    except (svc.ReviewError, conflicts.OwnMatterError) as exc:
        messages.error(request, str(exc))
    else:
        messages.success(
            request,
            "Photo approved." if action == "approve" else "Photo declined. The writer is told why.",
        )
    return redirect("vendor_review_moderation")
