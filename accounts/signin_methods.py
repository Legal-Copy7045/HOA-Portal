"""Sign-in methods on the People list (owner 2026-12-07).

"See on the people list, or be able to generate a list of, the MFA methods
each person is using (passkey, authenticator, SMS)." For each login: how many
passkeys and authenticator apps, and whether it uses phone codes (D164, a
homeowner's opt-in), as method types and counts only. Never a phone number,
a credential id, a key or a secret. Shown to whoever runs the access review
(``access_review.record``: the board; sysadmins never see owner data), for
the people their scope reaches; the CSV download is audited with how many
rows only.

This amends D164's "the board sees only how many people use phone codes":
the owner asked for each person's methods, phone codes included.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass

from django.contrib.auth.decorators import login_required
from django.db.models import Count
from django.http import HttpResponse
from django.utils import timezone

from audit.services import record_event
from core import policy
from core.lists import safe_cell

PERMISSION = "access_review.record"
PASSKEY = "Passkey"
APP = "Authenticator app"
PHONE = "Text message"
NONE_YET = "None yet"


@dataclass(frozen=True)
class Methods:
    passkeys: int = 0
    apps: int = 0
    phone: bool = False

    @property
    def any(self) -> bool:
        return bool(self.passkeys or self.apps or self.phone)

    @property
    def labels(self) -> list[str]:
        """'Passkey', '2 passkeys', 'Authenticator app', 'Text message'."""
        out = []
        if self.passkeys:
            out.append(PASSKEY if self.passkeys == 1 else f"{self.passkeys} passkeys")
        if self.apps:
            out.append(APP if self.apps == 1 else f"{self.apps} authenticator apps")
        if self.phone:
            out.append(PHONE)
        return out

    @property
    def text(self) -> str:
        return ", ".join(self.labels) or NONE_YET


def methods_for(viewer, user_ids) -> dict[int, Methods]:
    """login id -> Methods, in two queries whatever the number of logins.
    ``user_ids`` come from the viewer's scoped people; phone codes are read
    through the viewer's scope too."""
    from allauth.mfa.models import Authenticator

    from accounts.models import PhoneSignIn

    ids = {i for i in user_ids if i}
    if not ids:
        return {}
    counts: dict[int, dict[str, int]] = {}
    for row in (
        Authenticator.objects.filter(
            user_id__in=ids, type__in=[Authenticator.Type.WEBAUTHN, Authenticator.Type.TOTP]
        )
        .values("user_id", "type")
        .annotate(n=Count("id"))
    ):
        counts.setdefault(row["user_id"], {})[row["type"]] = row["n"]
    phones = set(
        PhoneSignIn.objects.for_user(viewer)
        .filter(user_id__in=ids)
        .values_list("user_id", flat=True)
    )
    return {
        uid: Methods(
            passkeys=counts.get(uid, {}).get(Authenticator.Type.WEBAUTHN, 0),
            apps=counts.get(uid, {}).get(Authenticator.Type.TOTP, 0),
            phone=uid in phones,
        )
        for uid in ids
    }


def rows(viewer) -> list[dict]:
    """Everyone the viewer's scope reaches who has a login, by name."""
    from community import people_list
    from community.models import Person

    people = list(
        Person.objects.for_user(viewer)
        .filter(merged_into__isnull=True, user__isnull=False)
        .select_related("user")
        .order_by("display_name", "pk")
    )
    summaries = people_list.summaries(viewer)
    empty = people_list.Summary()
    found = methods_for(viewer, [p.user_id for p in people])
    out = []
    for p in people:
        last = p.user.last_login
        out.append(
            {
                "name": p.display_name,
                "roles": ", ".join(c.label for c in summaries.get(p.pk, empty).roles),
                "methods": found.get(p.user_id, Methods()),
                "last_sign_in": timezone.localdate(last).isoformat() if last else "",
                "active": p.user.is_active,
            }
        )
    return out


@login_required
def signin_methods_csv(request):
    """People > Sign-in methods (CSV): name, roles, methods and the date of
    the last sign-in. Method types and counts only."""
    policy.require(request.user, PERMISSION)
    found = rows(request.user)
    record_event(
        "people.signin_methods_exported",
        request=request,
        actor=request.user,
        metadata={"rows": len(found)},
    )
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    stamp = timezone.localdate().isoformat()
    response["Content-Disposition"] = f'attachment; filename="sign-in-methods-{stamp}.csv"'
    response["Cache-Control"] = "no-store"
    writer = csv.writer(response)
    writer.writerow(
        [
            "Name",
            "Roles",
            "Sign-in methods",
            "Passkeys",
            "Authenticator apps",
            "Text message",
            "Login",
            "Last sign-in",
        ]
    )
    for r in found:
        m = r["methods"]
        writer.writerow(
            [
                safe_cell(r["name"]),
                safe_cell(r["roles"]),
                m.text,
                m.passkeys,
                m.apps,
                "Yes" if m.phone else "No",
                "Active" if r["active"] else "Switched off",
                r["last_sign_in"] or "Never",
            ]
        )
    return response
