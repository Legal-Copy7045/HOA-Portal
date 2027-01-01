"""The printed emergency access sheet (D-EMERGENCY-SHEET, owner 2026-12-22:
"the worst situation would be the need for it and it's incorrect").

The first half reads the commands and steps back out of the printed PDF and
carries them out against this very version of the portal, so a change that
breaks one cannot ship. The second half checks that a printout that is no
longer right is noticed and stays noticed."""

from __future__ import annotations

import datetime
import io
import re
import shlex
import subprocess  # nosec B404 - fixed scripts of ours, in a test
from pathlib import Path

import pytest
import yaml
from django.conf import settings
from django.core import mail
from django.core.management import call_command, get_commands
from django.core.management.base import CommandError
from django.db import DatabaseError, transaction
from django.test import Client
from django.urls import reverse
from django.utils import timezone
from pypdf import PdfReader

from audit.models import AuditEvent
from community.models import Role, RoleAssignment
from community.tests.factories import LotFactory, make_member
from core import credentials, emergency_sheet, recovery_kit
from core.models import EmergencySheet, EmergencySheetEvent, HostTask

pytestmark = pytest.mark.django_db

ROOT = Path(__file__).resolve().parents[2]
Kind = EmergencySheetEvent.Kind


@pytest.fixture
def admin():
    return make_member(board=True, roles=[Role.SYSADMIN])


@pytest.fixture
def director():
    return make_member(board=True)


def _client(user) -> Client:
    client = Client()
    client.force_login(user)
    return client


def _print(user) -> tuple[EmergencySheet, bytes]:
    """Through the page, as a sysadmin does it."""
    response = _client(user).post(reverse("emergency_sheet_print"))
    assert response.status_code == 200 and response["Content-Type"] == "application/pdf"
    return EmergencySheet.objects.order_by("-pk").first(), response.content


def _text(data: bytes) -> list[str]:
    return [page.extract_text() for page in PdfReader(io.BytesIO(data)).pages]


def _commands(data: bytes) -> list[str]:
    """The commands as someone types them: each run of Courier lines."""
    runs, current = [], []
    for page in PdfReader(io.BytesIO(data)).pages:
        found = []

        def visit(text, _cm, _tm, font, _size, found=found):
            if text.strip():
                mono = bool(font) and "Courier" in str(font.get("/BaseFont", ""))
                found.append((mono, text.strip("\n")))

        page.extract_text(visitor_text=visit)
        for mono, text in [*found, (False, "")]:
            if mono:
                current.append(text)
            elif current:
                runs.append("\n".join(current))
                current = []
    return runs


# --- The printed steps, carried out ---------------------------------------------------------


def test_the_printed_sign_in_command_works_as_typed(admin):
    """Side one, B: typed from the paper, it lets the locked-out person in."""
    _sheet, data = _print(admin)
    [command] = [c for c in _commands(data) if "breakglass" in c]
    # A shell reads it as two commands with every word in its place.
    parsed = subprocess.run(  # noqa: S603  # nosec B603 - fixed command, -n only
        ["/bin/bash", "-n", "-c", command], capture_output=True, text=True, timeout=10800
    )
    assert parsed.returncode == 0, parsed.stderr
    first, rest = command.split("\n", 1)
    assert first == "cd /opt/hoa-portal"
    words = shlex.split(rest.replace("\\\n", " "))

    # The server's side of it: the folder, the compose files, the service.
    install = (ROOT / "infra/poc/install.sh").read_text()
    assert 'APP_DIR="${APP_DIR:-/opt/hoa-portal}"' in install
    assert words[:3] == ["sudo", "docker", "compose"]
    files = [words[i + 1] for i, w in enumerate(words) if w == "-f"]
    assert "COMPOSE=(docker compose" in install
    used = re.search(r"COMPOSE=\(docker compose .*?((?: -f \S+)+)\)", install).group(1).split()
    assert files == [w for w in used if w != "-f"]
    services = set()
    for name in files:

        class Loader(yaml.SafeLoader):
            pass

        Loader.add_multi_constructor("!", lambda loader, suffix, node: None)
        services |= set(yaml.load((ROOT / name).read_text(), Loader=Loader)["services"])  # noqa: S506  # nosec B506
    start = words.index("exec")
    assert words[start + 1] in services
    assert words[start + 2 : start + 4] == ["python", "manage.py"]
    assert "WORKDIR /app" in (ROOT / "Dockerfile").read_text()

    # The portal's side: run exactly the printed words, then use the link.
    name, *args = words[start + 4 :]
    assert name in get_commands()
    out = io.StringIO()
    call_command(name, *args, stdout=out)
    link = re.search(re.escape(settings.PORTAL_BASE_URL) + r"(/\S+)", out.getvalue()).group(1)
    browser = Client()
    assert browser.get(link).status_code == 200
    assert browser.post(link).status_code == 302
    assert int(browser.session["_auth_user_id"]) == admin.pk
    assert Client().post(link).status_code == 404  # once, as the paper says


def test_the_printed_command_lets_someone_else_in(admin, director):
    """ "put their sign-in email after --email and leave --actor as it is"."""
    _sheet, data = _print(admin)
    [command] = [c for c in _commands(data) if "breakglass" in c]
    changed = command.replace(f"--email {admin.email}", f"--email {director.email}")
    assert changed != command
    words = shlex.split(changed.split("\n", 1)[1].replace("\\\n", " "))
    name, *args = words[words.index("manage.py") + 1 :]
    out = io.StringIO()
    call_command(name, *args, stdout=out)
    link = re.search(r"/signin/console/\S+", out.getvalue()).group(0)
    browser = Client()
    browser.post(link)
    assert int(browser.session["_auth_user_id"]) == director.pk


def test_the_printed_way_in_when_the_whole_board_is_locked_out(admin, director):
    """Step 3 of B: passkeys on file that nobody can use (owner 2026-12-22)."""
    make_member(board=True)
    _sheet, data = _print(admin)
    front = " ".join(_text(data)[0].split())
    assert f"type it again with {emergency_sheet.LOCKED_OUT} at the end" in front
    [command] = [c for c in _commands(data) if "breakglass" in c]
    typed = _args_of(command.split("\n"))
    name, *args = typed[typed.index("manage.py") + 1 :]
    with pytest.raises(CommandError, match=emergency_sheet.LOCKED_OUT):
        call_command(name, *args)
    out = io.StringIO()
    call_command(name, *args, emergency_sheet.LOCKED_OUT, stdout=out)
    browser = Client()
    browser.post(re.search(r"/signin/console/\S+", out.getvalue()).group(0))
    assert int(browser.session["_auth_user_id"]) == admin.pk


def test_the_printed_limits_of_the_link_are_the_real_ones(admin):
    from accounts import console_link

    front = " ".join(_text(_print(admin)[1])[0].split())
    assert "works once, for one hour" in front and console_link.MAX_AGE == 3600


def _install_parts(data: bytes) -> tuple[str, str, str]:
    """(repair this server, make a new server's key, install with it), as printed."""
    commands = _commands(data)
    [repair] = [c for c in commands if "--repair" in c]
    [key] = [c for c in commands if "ssh-keygen" in c]
    [fresh] = [c for c in commands if "git clone" in c]
    return repair, key, fresh


def test_the_printed_install_commands_match_the_installer(admin):
    _sheet, data = _print(admin)
    repair, key, fresh = _install_parts(data)
    guide = (ROOT / "docs/manual/sysadmin-setup.md").read_text()
    for command in (repair, key, fresh):
        parsed = subprocess.run(  # noqa: S603  # nosec B603 - as above
            ["/bin/bash", "-n", "-c", command], capture_output=True, text=True, timeout=10800
        )
        assert parsed.returncode == 0, parsed.stderr
        assert "curl" not in command  # nothing is fetched without the key (D-CODE-KEY)
    # The install guide says the same, line for line but the portal's own address.
    host = settings.PORTAL_BASE_URL.split("://", 1)[1]
    for line in [*key.split("\n"), *fresh.replace(f" --hostname {host}", "").split("\n")]:
        assert line.strip() in guide, line
    assert repair == "sudo bash /opt/hoa-portal/infra/poc/install.sh --repair"
    # One key file and one clone all the way through.
    clone, install = (shlex.split(c) for c in fresh.replace("\\\n", " ").split("\n"))
    made = shlex.split(key.split("\n", 1)[0])[-1]
    assert clone[1] == f"GIT_SSH_COMMAND=ssh -i {made}"
    assert clone[2:] == ["git", "clone", emergency_sheet.CODE, emergency_sheet.CODE_CLONE]
    assert install[:3] == ["sudo", "bash", f"{clone[-1]}/infra/poc/install.sh"]
    assert install[3:] == ["--code-key", made, "--hostname", host]
    lib = (ROOT / "infra/poc/lib.sh").read_text()
    repository = emergency_sheet.CODE_REPO
    address = emergency_sheet.CODE.replace(repository, "$CODE_REPO")
    assert f'CODE_SSH_URL="{address}"' in lib
    assert f'CODE_REPO="{repository}"' in lib  # the servers fetch the same one
    assert emergency_sheet.GITHUB_PRINT in lib
    front = " ".join(_text(data)[0].split())
    assert repository in front.replace(" ", "") or repository in front
    assert "Paste the token" in front and emergency_sheet.GITHUB_PRINT[:12] in front
    # The installer itself accepts the options (--help stops it before it does anything).
    helped = subprocess.run(  # noqa: S603  # nosec B603 - --help only
        ["/bin/bash", str(ROOT / "infra/poc/install.sh"), *install[3:], "--repair", "--help"],
        capture_output=True,
        text=True,
        timeout=10800,
    )
    assert helped.returncode == 0 and "--repair" in helped.stdout and "--code-key" in helped.stdout
    # The size of the new server is what the installer asks for.
    for needed in ("Ubuntu 24.04", "2 CPUs", "4 GB memory"):
        assert needed in front
    script = (ROOT / "infra/poc/install.sh").read_text()
    assert "MIN_CPUS=2" in script and "24.04" in script and "a 4 GB server" in script


def _args_of(lines: list[str]) -> list[str]:
    return shlex.split("\n".join(lines).split("\n", 1)[1].replace("\\\n", " "))


def test_an_unusual_sign_in_email_still_types_as_one_word():
    lines = emergency_sheet.signin_command("casey.o'brien@example.org", "a&b@example.org")
    words = _args_of(lines)
    assert words[words.index("--email") + 1] == "casey.o'brien@example.org"
    assert words[words.index("--actor") + 1] == "a&b@example.org"


def test_an_email_too_long_for_the_paper_is_refused_not_cut(admin):
    type(admin).objects.filter(pk=admin.pk).update(email=f"casey@{'long.' * 20}example.org")
    with pytest.raises(emergency_sheet.SheetError, match="too long"):
        emergency_sheet.print_sheet(admin)
    assert not EmergencySheet.objects.exists()


def test_the_printed_actor_is_one_the_console_accepts(admin, monkeypatch):
    """D164: a sysadmin held back until they use a passkey is not printed."""
    from core import elevation

    held = make_member(roles=[Role.SYSADMIN])
    people = [("A", held.email), ("B", admin.email)]
    real = elevation.held_back_outside_session
    monkeypatch.setattr(
        elevation, "held_back_outside_session", lambda u: u.pk == held.pk or real(u)
    )
    assert emergency_sheet.printed_actor(people) == admin.email
    assert emergency_sheet.printed_actor(people[:1]) == ""
    monkeypatch.setattr(elevation, "held_back_outside_session", lambda u: True)
    with pytest.raises(emergency_sheet.SheetError, match="passkey"):
        emergency_sheet.print_sheet(admin)


def test_every_page_and_button_a_step_names_is_there(admin, director, settings):
    """Steps A, C and D: the bold words are on the page the step means."""
    settings.DEPLOYMENT_STAGE = "poc"  # as a new server is installed
    from accounts import mfa_reset
    from accounts.models import VerificationMethod

    named = {
        words
        for style, text in emergency_sheet._steps("x", "x")
        if style == "para"
        for words in re.findall(r"\*\*(.+?)\*\*", text)
        if not words.startswith("If ")
    }
    listed = {w for page in emergency_sheet.PAGES for w in page.words}
    assert named == listed  # a new page name needs a row in PAGES

    owner = make_member(lots=[LotFactory()])
    mfa_reset.start_reset(
        subject=owner, verification_method=VerificationMethod.PHONE_KNOWN_NUMBER, actor=admin
    )
    pages = {
        "person_detail": (director, [owner.person.pk]),
        "decisions": (director, []),
        "people": (director, []),
    }
    for page in emergency_sheet.PAGES:
        user, args = pages.get(page.url_name, (admin, []))
        client = _client(user)
        if user is admin:
            _fresh(client)
        response = client.get(reverse(page.url_name, args=args))
        assert response.status_code == 200, page.url_name
        shown = " ".join(re.sub(r"<[^>]+>", " ", response.content.decode()).split())
        for words in page.words:
            assert words in shown, (page.url_name, words)


def _fresh(client) -> None:
    import time

    session = client.session
    session["account_authentication_methods"] = [
        {"method": "mfa", "type": "totp", "at": time.time(), "reauthenticated": True}
    ]
    session.save()


def test_the_board_can_replace_a_sysadmin_as_printed(admin, director):
    """Step C: two board members, no sysadmin needed."""
    from community import services
    from community.models import SysadminNomination

    third = make_member(board=True)
    new = make_member(board=True)
    services.nominate_sysadmin(person=new.person, actor=director)
    nomination = SysadminNomination.objects.unscoped("test").latest("pk")
    services.approve_sysadmin(nomination, actor=third)
    assert (
        RoleAssignment.objects.unscoped("test")
        .active()
        .filter(person=new.person, role=Role.SYSADMIN)
        .exists()
    )


# --- What is on the paper ---------------------------------------------------------------------


def test_one_sheet_both_sides_with_every_service_in_use(admin, monkeypatch):
    make_member(roles=[Role.SYSADMIN])
    monkeypatch.setattr(emergency_sheet, "_in_use", lambda service: True)
    _sheet, data = _print(admin)
    pages = _text(data)
    assert len(pages) == 2
    back = " ".join(pages[1].split())
    for label in emergency_sheet.accounts():
        assert label in back, label
    assert "never the password itself" in back
    front = " ".join(pages[0].split())
    assert settings.PORTAL_BASE_URL in front and admin.email in front


def test_many_sysadmins_still_fit_on_one_sheet(admin, monkeypatch):
    monkeypatch.setattr(emergency_sheet, "_in_use", lambda service: True)
    people = [
        (f"Morgan Longername-Example {n}", f"morgan.longername-example.{n}@example.com")
        for n in range(8)
    ]
    monkeypatch.setattr(emergency_sheet, "sysadmins", lambda: people)
    monkeypatch.setattr(emergency_sheet, "printed_actor", lambda _people: people[6][1])
    _sheet, data = _print(admin)
    pages = _text(data)
    assert len(pages) == 2
    front = " ".join(pages[0].split())
    assert f"({people[6][1]})" in front and "and 4 more" in front


def test_a_sysadmin_the_sheet_does_not_name_never_makes_it_out_of_date(admin, monkeypatch):
    people = [(f"Casey {n}", f"casey.{n}@example.com") for n in range(5)]
    monkeypatch.setattr(emergency_sheet, "sysadmins", lambda: people)
    monkeypatch.setattr(emergency_sheet, "printed_actor", lambda _people: people[0][1])

    def said():
        return next(p.text for p in emergency_sheet.parts() if p.key == "sysadmins")

    before = said()
    people[4] = ("Casey 4", "new.address@example.com")
    assert said() == before
    people[1] = ("Casey 1", "new.address@example.com")
    assert said() != before
    people.append(("Casey 5", "casey.5@example.com"))
    assert "2" in said().split("]], ")[1]  # how many more there are is printed too


def test_every_service_says_whether_it_has_a_login():
    for service in credentials.SERVICES:
        emergency_sheet.account_for(service.key)  # KeyError: add it to ACCOUNTS
    assert set(emergency_sheet.ACCOUNTS) <= set(credentials.BY_KEY)


def test_web_and_the_worker_list_the_same_logins(settings):
    """Web prints, the worker reminds: a key in .env must be known to both, by
    its value, its ``_SET`` flag or its service's name (docker-compose.yml)."""
    text = (ROOT / "docker-compose.yml").read_text()
    shared = text[: text.index("\nservices:")]
    # Web and the worker only: the shared block never names the backups' write key.
    named = re.search(r"WORKER_KEY_SERVICES: &worker-key-services \"(.*)\"", text).group(1)
    assert "WORKER_KEY_SERVICES: *worker-key-services" in text[text.index("\n  worker:") :]
    for service in credentials.SERVICES:
        if service.method or not emergency_sheet.account_for(service.key):
            continue
        for f in service.fields:
            if not (f.secret and f.required) or not re.search(rf"^\s+{f.name}:", text, re.M):
                continue  # not a key .env can hold
            known = re.search(rf"^  {f.name}(_SET)?:", shared, re.M)
            assert known or f"${{{f.name}:+{service.key},}}" in named, f.name
    assert "Off-site backup storage" not in emergency_sheet.accounts()
    settings.WORKER_KEY_SERVICES = ["offsite_backup"]
    assert "Off-site backup storage" in emergency_sheet.accounts()


def test_no_secret_is_printed_or_kept(admin, settings):
    settings.STRIPE_SECRET_KEY = "rk_test_" + "TESTONLY0000"  # fictional
    credentials.forget()
    sheet, data = _print(admin)
    text = "\n".join(_text(data))
    assert "Stripe (online payments)" in text
    assert "TESTONLY0000" not in text and settings.SECRET_KEY not in text
    # The kept record is fingerprints: no address, name or email in words.
    kept = repr(sheet.facts)
    assert admin.email not in kept and settings.PORTAL_BASE_URL not in kept
    assert all(re.fullmatch(r"[0-9a-f]{64}", v) for v in sheet.facts.values())
    [event] = AuditEvent.objects.filter(action="system.emergency_sheet_printed")
    assert event.metadata == {"sheet": sheet.pk}


def test_the_records_cannot_be_changed(admin):
    sheet, _ = _print(admin)
    with pytest.raises(DatabaseError), transaction.atomic():
        EmergencySheet.objects.filter(pk=sheet.pk)._raw_delete("default")


# --- Who ---------------------------------------------------------------------------------------


def test_a_sysadmin_prints_the_board_confirms_nobody_else_sees_it(admin, director):
    sheet, _ = _print(admin)
    page, print_ = reverse("emergency_sheet"), reverse("emergency_sheet_print")
    board = _client(director)
    assert board.get(page).status_code == 200
    assert board.post(print_).status_code == 403
    for user in (
        make_member(lots=[LotFactory()]),
        make_member(roles=[Role.AUDITOR]),
        make_member(roles=[Role.ARC_REVIEWER]),
    ):
        client = _client(user)
        assert client.get(page).status_code == 403
        assert client.post(page, {"sheet": sheet.number, "kind": "stored"}).status_code == 403
        assert client.post(print_).status_code == 403
    assert EmergencySheet.objects.count() == 1 and not EmergencySheetEvent.objects.exists()
    board.post(page, {"sheet": sheet.number, "kind": "stored"})
    event = EmergencySheetEvent.objects.get()
    assert (event.kind, event.by_id) == (Kind.STORED, director.pk)


def test_a_crafted_sheet_number_is_refused_plainly(admin):
    _print(admin)
    page = reverse("emergency_sheet")
    assert _client(admin).post(page, {"sheet": "9" * 5000, "kind": "stored"}).status_code == 302
    assert not EmergencySheetEvent.objects.exists()


def test_opening_the_print_address_prints_nothing(admin):
    assert _client(admin).get(reverse("emergency_sheet_print")).status_code == 302
    assert not EmergencySheet.objects.exists()


def test_the_page_names_no_command(admin):
    _print(admin)
    page = _client(admin).get(reverse("emergency_sheet")).content.decode()
    for word in ("sudo", "docker", "manage.py", "breakglass", "curl"):  # D117
        assert word not in page


# --- Noticing that the paper is no longer right -----------------------------------------------


def _stored(user) -> EmergencySheet:
    sheet, _ = _print(user)
    emergency_sheet.confirm(user, sheet.number, Kind.STORED)
    return sheet


def _change_address(settings, admin, monkeypatch):
    settings.PORTAL_BASE_URL = "https://moved.example.org"


def _add_sysadmin(settings, admin, monkeypatch):
    make_member(roles=[Role.SYSADMIN])


def _change_email(settings, admin, monkeypatch):
    type(admin).objects.filter(pk=admin.pk).update(email="new-address@example.org")


def _new_kit(settings, admin, monkeypatch):
    HostTask.objects.create(
        kind=HostTask.Kind.RECOVERY_KIT,
        requested_by=admin,
        state=HostTask.State.SUCCEEDED,
        finished_at=timezone.now(),
        downloaded_at=timezone.now(),
    )
    assert recovery_kit.last_downloaded() is not None


def _new_service(settings, admin, monkeypatch):
    settings.STRIPE_SECRET_KEY = "rk_test_" + "TESTONLY0000"  # fictional
    credentials.forget()


def _new_steps(settings, admin, monkeypatch):
    monkeypatch.setattr(emergency_sheet, "COMPOSE", "sudo docker compose -f other.yml")


@pytest.mark.parametrize(
    ("change", "label"),
    [
        (_change_address, "the portal's address"),
        (_add_sysadmin, "the sysadmins or their sign-in emails"),
        (_change_email, "the sysadmins or their sign-in emails"),
        (_new_kit, "the recovery kit"),
        (_new_service, "the outside services in use"),
        (_new_steps, "the steps or commands"),
    ],
)
def test_a_change_makes_the_sheet_out_of_date(settings, admin, monkeypatch, change, label):
    _stored(admin)
    assert emergency_sheet.status()["state"] == "current"
    change(settings, admin, monkeypatch)
    st = emergency_sheet.status()
    assert (st["state"], st["changed"]) == ("stale", [label])


def test_a_new_release_alone_does_not(settings, admin):
    """The installer of any release fetches the newest one."""
    _stored(admin)
    settings.APP_RELEASE = "99.0.0"
    assert emergency_sheet.status()["state"] == "current"
    script = (ROOT / "infra/poc/install.sh").read_text()
    assert "fetches the newest release" in script


def test_only_a_confirmed_new_sheet_ends_the_reminder(settings, admin, director):
    old = _stored(admin)
    settings.PORTAL_BASE_URL = "https://moved.example.org"
    new, _ = _print(admin)
    st = emergency_sheet.status()
    assert st["state"] == "unstored" and st["envelope"].pk == old.pk  # printing is not enough
    with pytest.raises(emergency_sheet.SheetError):
        emergency_sheet.confirm(director, old.number, Kind.CHECKED)  # the old one is wrong
    with pytest.raises(emergency_sheet.SheetError):
        emergency_sheet.confirm(director, old.number, Kind.STORED)
    emergency_sheet.confirm(director, new.number, Kind.STORED)
    assert emergency_sheet.status()["state"] == "current"


def test_a_print_that_went_out_of_date_before_it_was_stored_is_refused(settings, admin):
    sheet, _ = _print(admin)
    settings.PORTAL_BASE_URL = "https://moved.example.org"
    with pytest.raises(emergency_sheet.SheetError):
        emergency_sheet.confirm(admin, sheet.number, Kind.STORED)
    assert emergency_sheet.status()["state"] == "stale"


def test_two_people_confirming_the_same_sheet_is_fine(admin, director):
    sheet, _ = _print(admin)
    first = emergency_sheet.confirm(admin, sheet.number, Kind.STORED)
    assert emergency_sheet.confirm(director, sheet.number, Kind.STORED).pk == first.pk
    assert EmergencySheetEvent.objects.count() == 1


def test_another_time_zone_alone_leaves_the_kit_right(settings, admin, monkeypatch):
    _new_kit(settings, admin, monkeypatch)
    _stored(admin)
    with timezone.override("America/Denver"):
        assert emergency_sheet.status()["state"] == "current"


def test_a_reminder_one_group_never_got_is_tried_again(settings, admin, director, monkeypatch):
    """A sysadmin whose mailbox is gone never keeps it from the board."""
    from comms import notify

    real = notify.mail_board
    _stored(admin)
    settings.PORTAL_BASE_URL = "https://moved.example.org"
    with monkeypatch.context() as m:
        m.setattr(notify, "mail_board", lambda to, **kw: 0 if admin.email in to else real(to, **kw))
        assert emergency_sheet.remind() == 1  # the board
        assert emergency_sheet.remind() == 0  # not every day
    assert emergency_sheet.remind() == 1  # the sysadmin, once it can be sent


def test_an_old_page_is_told_which_sheet_is_right(admin):
    old = _stored(admin)
    new = _stored(admin)
    for kind in (Kind.STORED, Kind.CHECKED):
        with pytest.raises(emergency_sheet.SheetError, match=f"{new.number} is in the envelope"):
            emergency_sheet.confirm(admin, old.number, kind)


def test_ubuntu_pro_attached_on_the_server_itself_is_listed(monkeypatch):
    assert "Ubuntu Pro (server updates)" not in emergency_sheet.accounts()
    monkeypatch.setattr(emergency_sheet, "_pro_attached", lambda: True)
    assert "Ubuntu Pro (server updates)" in emergency_sheet.accounts()
    [listed] = [p.text for p in emergency_sheet.parts() if p.key == "accounts"]
    assert "Ubuntu Pro" not in listed  # a missed report never calls the paper wrong


def test_an_extra_print_leaves_a_right_sheet_in_the_envelope(admin):
    kept = _stored(admin)
    _print(admin)
    st = emergency_sheet.status()
    assert st["state"] == "current" and st["envelope"].pk == kept.pk and st["can_store"]


def test_the_handwritten_part_is_asked_about_every_six_months(admin, director, monkeypatch):
    sheet = _stored(admin)
    later = timezone.now() + datetime.timedelta(days=emergency_sheet.CHECK_DAYS, minutes=1)
    monkeypatch.setattr(emergency_sheet.timezone, "now", lambda: later)
    assert emergency_sheet.status()["state"] == "check"
    assert [i.title for i in emergency_sheet.board_items(director)] == [
        "Check the emergency sheet in the envelope"
    ]
    event = emergency_sheet.confirm(director, sheet.number, Kind.CHECKED)
    assert event.kind == Kind.CHECKED
    monkeypatch.undo()
    assert emergency_sheet.status()["checked"].pk == event.pk


def test_nothing_is_asked_about_a_sheet_nobody_printed(admin):
    assert emergency_sheet.status()["state"] == "none"
    assert emergency_sheet.board_items(admin) == [] and emergency_sheet.remind() == 0


def test_my_items_and_the_dashboard_say_so(settings, admin, director):
    _stored(admin)
    owner = make_member(lots=[LotFactory()])
    settings.PORTAL_BASE_URL = "https://moved.example.org"
    [item] = emergency_sheet.board_items(admin)
    assert item.title == "Print a new emergency sheet" and "portal's address" in item.detail
    assert emergency_sheet.board_items(director) == []  # only a sysadmin prints
    assert emergency_sheet.board_items(owner) == []
    page = _client(admin).get(reverse("sysadmin_home")).content.decode()
    assert "The printed emergency sheet is out of date" in page


def test_the_email_goes_once_then_monthly_and_names_the_part(
    settings, admin, director, monkeypatch
):
    _stored(admin)
    mail.outbox.clear()
    assert emergency_sheet.remind() == 0
    settings.PORTAL_BASE_URL = "https://moved.example.org"
    assert emergency_sheet.remind() == 2
    assert {m.to[0] for m in mail.outbox} == {admin.email, director.email}
    subjects = {m.to[0]: m.subject for m in mail.outbox}
    assert "Ask a sysadmin" in subjects[director.email]  # the board cannot print
    assert "Ask a sysadmin" not in subjects[admin.email]
    body = mail.outbox[0].body
    assert "the portal's address" in body and reverse("emergency_sheet") in body
    for word in ("sudo", "docker", "manage.py", "curl"):  # D117
        assert word not in body
    assert emergency_sheet.remind() == 0  # not every day
    make_member(roles=[Role.SYSADMIN])
    assert emergency_sheet.remind() == 3  # something else changed: said at once
    real = timezone.now()
    monkeypatch.setattr(emergency_sheet.timezone, "now", lambda: real + datetime.timedelta(days=31))
    assert emergency_sheet.remind() == 3  # still not fixed a month later


def test_an_unconfirmed_print_is_emailed_about_after_a_day(admin, monkeypatch):
    _print(admin)
    assert emergency_sheet.remind() == 0
    real = timezone.now()
    monkeypatch.setattr(
        emergency_sheet.timezone, "now", lambda: real + datetime.timedelta(hours=25)
    )
    assert emergency_sheet.remind() == 1


def test_a_portal_in_another_folder_is_named_as_it_is(admin, settings):
    """#507: a wrong folder would send the reader nowhere and make a second copy."""
    _stored(admin)
    settings.HOST_APP_DIR = "/srv/my portal"
    assert emergency_sheet.status()["changed"] == ["the steps or commands"]
    commands = _commands(_print(admin)[1])
    [signin] = [c for c in commands if "breakglass" in c]
    assert signin.startswith("cd '/srv/my portal'\n")
    [repair] = [c for c in commands if "--repair" in c]
    assert shlex.split(repair)[2] == "/srv/my portal/infra/poc/install.sh"
    [fresh] = [c for c in commands if "git clone" in c]
    assert "my portal" not in fresh  # a new server gets the installer's own folder


def test_the_scripts_tell_the_portal_its_folder(tmp_path):
    env = tmp_path / ".env"
    env.write_text("A=1\n")

    def told(folder):
        script = f'source "{ROOT}/infra/poc/lib.sh"; ensure_app_dir "$1" "$2"'
        subprocess.run(  # noqa: S603  # nosec B603 - fixed command, a test file
            ["/bin/bash", "-c", script, "t", str(env), folder],
            check=True,
            timeout=10800,
            capture_output=True,
            text=True,
        )
        return env.read_text()

    assert told("/opt/hoa-portal") == "A=1\n"
    assert told("/srv/portal") == "A=1\nHOST_APP_DIR=/srv/portal\n"
    assert told("/srv/portal") == "A=1\nHOST_APP_DIR=/srv/portal\n"
    assert told("/opt/hoa-portal") == "A=1\nHOST_APP_DIR=/opt/hoa-portal\n"
    (tmp_path / "real").mkdir()
    (tmp_path / "link").symlink_to(tmp_path / "real")
    through_link = told(str(tmp_path / "link"))
    assert f"HOST_APP_DIR={tmp_path}/real\n" in through_link
    assert told(str(tmp_path / "real")) == through_link
    # Compose would read "$al" as a setting and cut the folder short (#535).
    quoted = told("/srv/port$al")
    assert "HOST_APP_DIR='/srv/port$al'\n" in quoted
    assert told("/srv/port$al") == quoted
    env.write_text("A=1\nHOST_APP_DIR=/srv/port$al\n")  # as an earlier release wrote it
    assert told("/srv/port$al") == "A=1\nHOST_APP_DIR='/srv/port$al'\n"
    # A last backslash would leave the quotes open and .env unreadable (#547): refused, and
    # the sheet never names another folder (#553).
    # An apostrophe would close them early.
    for folder in ("/srv/port$al\\", "/srv/o'port$al"):
        with pytest.raises(subprocess.CalledProcessError) as refused:
            told(folder)
        assert "Rename the folder" in refused.value.stderr
        assert refused.value.returncode == 9  # not the 1 of a file that can't be written
    assert env.read_text() == "A=1\nHOST_APP_DIR='/srv/port$al'\n"
    for script in ("start-portal.sh", "update-portal.sh"):
        assert 'ensure_app_dir .env "$APP_DIR"' in (ROOT / "infra/poc" / script).read_text()


def test_one_address_that_never_got_it_is_tried_again(settings, admin, director, monkeypatch):
    """#507: within a group too, and nobody else is mailed twice."""
    from comms import notify

    second = make_member(board=True)
    _stored(admin)
    settings.PORTAL_BASE_URL = "https://moved.example.org"
    real = notify.mail_board
    with monkeypatch.context() as m:
        m.setattr(
            notify, "mail_board", lambda to, **kw: 0 if second.email in to else real(to, **kw)
        )
        assert emergency_sheet.remind() == 2
    mail.outbox.clear()
    assert emergency_sheet.remind() == 1
    assert [m.to for m in mail.outbox] == [[second.email]]


def test_the_row_number_alone_confirms_nothing(admin):
    """#507: after a restore the same row number can be another print's."""
    sheet, _data = _print(admin)
    client = _client(admin)
    page = client.get(reverse("emergency_sheet")).content.decode()
    assert f'name="sheet" value="{sheet.number}"' in page
    for number in (str(sheet.pk), f"{sheet.pk}-0", ""):
        client.post(reverse("emergency_sheet"), {"sheet": number, "kind": "stored"})
        assert emergency_sheet.status()["state"] == "unstored"
    client.post(reverse("emergency_sheet"), {"sheet": sheet.number, "kind": "stored"})
    assert emergency_sheet.status()["state"] == "current"


def test_a_kit_saved_while_printing_does_not_make_the_paper_wrong(admin, monkeypatch):
    """#507: the fingerprint and the PDF come from one reading."""
    asked = []
    real = emergency_sheet._kit
    monkeypatch.setattr(emergency_sheet, "_kit", lambda: asked.append(1) or real())
    _print(admin)
    assert len(asked) == 1


def test_after_a_restore_the_envelope_is_checked(admin, director):
    """#507: the restored records may know an older sheet than the one in the envelope."""
    sheet = _stored(admin)
    call_command("start_record_chain", reason="restore")
    assert emergency_sheet.status()["state"] == "check"
    [item] = emergency_sheet.board_items(director)
    assert "restored from a backup" in item.detail and sheet.number in item.detail
    page = _client(director).get(reverse("emergency_sheet")).content.decode()
    assert "restored from a backup" in page and "ask a sysadmin to print a new one" in page
    emergency_sheet.confirm(director, sheet.number, Kind.CHECKED)
    assert emergency_sheet.status()["state"] == "current"


def test_a_sheet_printed_after_a_restore_is_the_one_to_confirm(admin, director):
    _stored(admin)
    call_command("start_record_chain", reason="restore")
    newer, _ = _print(admin)
    st = emergency_sheet.status()
    assert st["state"] == "unstored" and newer.number in emergency_sheet.words(st)[0]
    emergency_sheet.confirm(director, newer.number, Kind.STORED)
    assert emergency_sheet.status()["state"] == "current"


def test_a_restore_from_before_the_envelope_was_confirmed(admin, director):
    call_command("start_record_chain", reason="restore")
    assert emergency_sheet.remind() == 0  # no sheet record to note it on: the pages say it
    page = _client(admin).get(reverse("emergency_sheet")).content.decode()
    assert "knows of no emergency sheet" in page
    page = _client(admin).get(reverse("sysadmin_home")).content.decode()
    assert "restored from a backup and knows of none" in page
    sheet, _ = _print(admin)
    assert emergency_sheet.status()["state"] == "unstored"
    call_command("start_record_chain", reason="restore")
    assert emergency_sheet.status()["state"] == "check"
    [item] = emergency_sheet.board_items(director)
    assert f"if it isn't no. {sheet.number}, a sysadmin prints" in item.detail
    for name in ("emergency_sheet", "sysadmin_home"):
        page = _client(admin).get(reverse(name)).content.decode()
        assert "restored from a backup" in page and sheet.number in page
    emergency_sheet.confirm(director, sheet.number, Kind.STORED)
    assert emergency_sheet.status()["state"] == "current"


def test_after_a_restore_a_newer_unconfirmed_sheet_counts_too(admin, director):
    old = _stored(admin)
    newer, _ = _print(admin)
    call_command("start_record_chain", reason="restore")
    [item] = emergency_sheet.board_items(director)
    assert f"no. {old.number} or no. {newer.number}, a sysadmin" in item.detail


def test_github_is_listed_though_it_was_once_marked_as_not_had(admin):
    """A new server needs that login now (D-CODE-KEY); the old answer no longer hides the line."""
    from core.models import EmergencySheetAnswer

    for slot in ("github", "vault"):
        EmergencySheetAnswer.objects.create(slot=slot, copies={}, unused=True, by=admin)
    back = _text(emergency_sheet.print_sheet(admin)[1])[1]
    assert emergency_sheet.ALWAYS["github"] in back
    assert emergency_sheet.ALWAYS["vault"] not in back
