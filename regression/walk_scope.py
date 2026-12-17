"""What a release's walk covers (D-WALK-NIGHTLY, owner 2026-12-15: "Do full walks overnight";
"Only the areas it changes").

The whole walk (every role, page, state and flow, about 90 minutes) runs once a night on main
on the owner's PC (.github/workflows/nightly-walkthrough.yml) and its findings are the morning
list. A pull request's walk covers only what the pull request changes:

    python3 regression/walk_scope.py plan [BASE]   # the plan as JSON (BASE default origin/main)
    python3 regression/walk_scope.py write OUT [BASE]  # the plan with the pages' address
                                                       # patterns, for walkthrough.js (WALK_SCOPE)

How a changed file counts:

- a view module (a module that urls.py routes to): that module's pages;
- any other Python file of an app (models, forms, services, migrations...): every page of the app;
- a template: the pages of every view module that uses it, directly or through templates that
  include or extend it (found by its name in the code); a template only shared parts use
  (templatetags, context processors, base.html, partials) counts as shared;
- shared files (static/, base.html, partials, widgets, template tags, the menu, requirements, the
  demo data): no pages of their own; every role's home page is walked as a quick check, and the
  nightly walk covers the rest (owner chose 2026-12-15);
- a flow's own files (regression/flows/<key>.flow.js, scene_<key>.py): that flow; the flows'
  shared files (run.js, lib.js, scene.py...): every flow. A flow also runs when a page it opens
  is in the plan;
- the walk's own tools (walkthrough.js, the rules, run.py, walk_baseline.py...): every flow
  and every role's home page (owner 2026-12-16: the flow runner lives in them);
- the Help guides' pictures (guide_pictures.py, guide_shots.yaml, community/guide_files/): the
  guide checks;
- tests, docs, the changelog and the regression IDs and catalogue: nothing.

Nothing people see changed: no walk at all. Standard library plus Django (for the routes)."""

from __future__ import annotations

import json
import os
import re
import subprocess  # nosec B404 - git only, fixed arguments
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APPS = (
    "accounts",
    "analytics",
    "arc",
    "audit",
    "comms",
    "community",
    "compliance",
    "core",
    "documents",
    "governance",
    "ledger",
    "operations",
    "payments",
    "reports",
)
NOTHING = [
    r"(^|/)tests/",
    r"(^|/)conftest\.py$",
    r"^docs/",
    r"^CHANGELOG\.md$",
    r"^VERSION$",
    r"^CLAUDE\.md$",
    r"^README\.md$",
    r"^LICENSE$",
    r"^\.github/",
    r"^\.claude/",
    r"^regression/(ids|catalogue|reviews|baselines|personas|tests|tools)/",
    r"^regression/[^/]+\.(md|ya?ml)$",
    r"^regression/(report|readiness|release_logs|catalogue|gate|standard|walkthrough_report|nightly_report|walk_scope)\.py$",
    r"^infra/",
    r"^scripts/",
    r"^docker",
    r"^Dockerfile$",
    r"\.md$",
    r"^templates/email/",
    r"/templates/email/",
    r"^templates/(403|404|email_unavailable|upload_too_large)\.html$",
    r"^core/(scoping_[a-z_]+\.(ya?ml|txt)|guard_inventory\.py)$",
]
SHARED = [
    r"^static/",
    r"^templates/(base\.html|partials/|widgets/|django/)",
    r"/templatetags/",
    r"^core/(navigation|context_processors|middleware|policy|features|settings/)",
    r"^core/(urls|settings)\.py$",
    r"^requirements/",
    r"(^|/)seed[^/]*\.py$",
    r"(^|/)demo[^/]*\.py$",
    r"^regression/(page_setup|page_settings|fake_services)\.py$",
    r"/static/",
]
TOOLS = [
    r"^regression/(run|walk_rules|walk_baseline|walk_progress)\.",
    r"^regression/(walkthrough|walk_rules|layout_rules|effort|pages|passkey)\.js$",
    r"^regression/package(-lock)?\.json$",
]
GUIDES = [r"^regression/guide", r"^community/guide_files/"]
FLOW_OWN = re.compile(r"^regression/flows/(?:scene_)?([a-z0-9_]+?)(?:\.flow\.js|\.py)$")
FLOW_SHARED = re.compile(
    r"^regression/flows/(run|lib|qr|dark)\.js$|^regression/flows/(scene|__init__)\.py$"
)


def _any(patterns: list[str], path: str) -> bool:
    return any(re.search(p, path) for p in patterns)


def changed_files(base: str = "origin/main") -> list[str]:
    """The files this branch changes since its merge base with ``base``."""
    out = subprocess.run(  # nosec B603 B607
        [
            "git",
            "-c",
            "core.quotePath=false",
            "diff",
            "-z",
            "--no-renames",
            "--name-only",
            f"{base}...HEAD",
        ],
        cwd=ROOT,
        capture_output=True,
        check=True,
    )
    return [f for f in out.stdout.decode("utf-8", "replace").split("\0") if f]


def flow_keys() -> list[str]:
    keys = []
    for f in sorted((ROOT / "regression" / "flows").glob("*.flow.js")):
        found = re.search(r"key:\s*'([a-z0-9_]+)'", f.read_text(encoding="utf-8"))
        if found:
            keys.append(found.group(1))
    return keys


def _template_name(path: str) -> str | None:
    """'templates/arc/detail.html' or 'arc/templates/arc/detail.html' -> 'arc/detail.html'."""
    found = re.match(r"^(?:[a-z_]+/)?templates/(.+\.(?:html|txt|js|svg))$", path)
    return found.group(1) if found else None


def _sources() -> dict[str, str]:
    """Every template and non-test Python file of the apps, by path, with its text."""
    found = {}
    for top in ("templates", *APPS):
        for f in (ROOT / top).rglob("*"):
            rel = f.relative_to(ROOT).as_posix()
            if (
                f.suffix not in (".py", ".html", ".txt")
                or "/tests/" in f"/{rel}"
                or "/migrations/" in rel
            ):
                continue
            found[rel] = f.read_text(encoding="utf-8", errors="replace")
    return found


def users_of_template(name: str, sources: dict[str, str]) -> set[str]:
    """Every Python file that uses template ``name``, directly or through templates that include
    or extend it (the template's name quoted in the file). Shared ones end the search as 'shared'."""
    seen, todo, files = {name}, [name], set()
    while todo:
        current = todo.pop()
        quoted = re.compile(r"""["']""" + re.escape(current) + r"""["']""")
        for path, text in sources.items():
            if not quoted.search(text):
                continue
            if path.endswith(".py"):
                files.add(path)
                continue
            other = _template_name(path)
            if other and other not in seen:
                seen.add(other)
                todo.append(other)
    return files


def _module(path: str) -> str:
    """'ledger/books/views.py' -> 'ledger.books.views'; a package's __init__.py -> the package."""
    name = path[:-3].replace("/", ".")
    return name[: -len(".__init__")] if name.endswith(".__init__") else name


def _imports(text: str, path: str, module: str) -> bool:
    """Whether the file at ``path`` (text ``text``) imports ``module`` (absolute or relative)."""
    package, _, leaf = module.rpartition(".")
    here = _module(path).rpartition(".")[0] if not path.endswith("__init__.py") else _module(path)
    ways = [
        rf"(^|\s)(from|import)\s+{re.escape(module)}(\s|$|,|\.)",
        rf"^\s*from\s+{re.escape(package)}\s+import\s+[^\n]*\b{re.escape(leaf)}\b",
    ]
    if package == here:
        ways += [
            rf"^\s*from\s+\.{re.escape(leaf)}(\s|\.)",
            rf"^\s*from\s+\.\s+import\s+[^\n]*\b{re.escape(leaf)}\b",
        ]
    return any(re.search(w, text, re.M) for w in ways)


def importers(
    path: str, sources: dict[str, str], view_files: set[str], depth: int = 1
) -> tuple[set[str], bool]:
    """The view modules that import the module at ``path`` (directly: one step, ``depth``; a
    chain fans out to most of the site, and the nightly walk covers what this misses), and
    whether a shared part (template tags, the menu...) imports it. A model or migration counts
    as the app's models module."""
    if path.endswith("/models.py") or "/migrations/" in path:
        path = path.split("/", 1)[0] + "/models.py"
    views: set[str] = set()
    shared = False
    seen, layer = {path}, [path]
    for _ in range(depth):
        nxt = []
        for current in layer:
            module = _module(current)
            for other, text in sources.items():
                if not other.endswith(".py") or other in seen or not _imports(text, other, module):
                    continue
                seen.add(other)
                if other in view_files:
                    views.add(other)
                elif _any(SHARED, other):
                    shared = True
                else:
                    nxt.append(other)
        layer = nxt
    return views, shared


def _view_modules() -> set[str]:
    """Modules that urls.py routes to (as file paths), read from the routes."""
    return {r["file"] for r in routes()}


def plan(files: list[str], view_files: set[str] | None = None) -> dict:
    """Which pages, flows and checks a change to ``files`` needs."""
    view_files = _view_modules() if view_files is None else view_files
    keys = flow_keys()
    result = {
        "modules": set(),
        "apps": set(),
        "flows": set(),
        "home": False,
        "guides": False,
        "why": [],
    }
    sources: dict[str, str] | None = None

    direct: set[str] = (
        set()
    )  # view modules changed themselves or through a template (the flows' cue)

    def code_file(path: str, why: str) -> None:
        if _any(SHARED, path):
            result["home"] = True
            result["why"].append(f"{why}: shared ({path}); the nightly walk covers every page")
        elif path in view_files:
            result["modules"].add(path)
            direct.add(path)
            result["why"].append(f"{why}: its pages")
        elif path.split("/", 1)[0] in APPS:
            nonlocal sources
            sources = _sources() if sources is None else sources
            views, shared = importers(path, sources, view_files)
            if shared:
                result["home"] = True
            if views:
                result["modules"].update(views)
                result["why"].append(
                    f"{why}: the pages of {len(views)} view module(s) that import it"
                    + (" (and shared parts)" if shared else "")
                )
            else:
                result["why"].append(
                    f"{why}: no page's view imports it directly; the nightly walk covers it"
                )

    for path in files:
        if _any(GUIDES, path):
            result["guides"] = True
            result["why"].append(f"{path}: the Help guides' checks")
            continue
        own = FLOW_OWN.match(path)
        if own and own.group(1) in keys:
            result["flows"].add(own.group(1))
            result["why"].append(f"{path}: flow {own.group(1)}")
            continue
        if FLOW_SHARED.match(path):
            result["flows"].update(keys)
            result["home"] = True
            result["why"].append(f"{path}: every flow")
            continue
        if _any(TOOLS, path):
            # Owner 2026-12-16 ("yes"): the flow runner and the walk's checks
            # are in these files, so every flow runs with the home pages.
            result["flows"].update(keys)
            result["home"] = True
            result["why"].append(f"{path}: the walk's own tools (every flow and the home pages)")
            continue
        if _any(NOTHING, path):
            continue
        if _any(SHARED, path):
            result["home"] = True
            result["why"].append(f"{path}: shared; every role's home page now, every page tonight")
            continue
        name = _template_name(path)
        if name:
            sources = _sources() if sources is None else sources
            users = users_of_template(name, sources)
            if not users:
                # Extended or included only by shared parts (or by nothing found): shared.
                result["home"] = True
                result["why"].append(f"{path}: no view uses it by name; treated as shared")
            for user in sorted(users):
                code_file(user, f"{path} (used by {user})")
            continue
        if path.endswith(".py"):
            code_file(path, path)
            continue
        # Anything else that could change a page (a new kind of file): the app it lives in.
        app = path.split("/", 1)[0]
        if app in APPS:
            result["apps"].add(app)
            result["why"].append(f"{path}: every page of {app}")
    return {
        "modules": sorted(result["modules"]),
        "flow_modules": sorted(direct),
        "apps": sorted(result["apps"]),
        "flows": sorted(result["flows"]),
        "home": result["home"],
        "guides": result["guides"],
        "why": result["why"],
    }


# --- routes (Django) -----------------------------------------------------------------------


def _django() -> None:
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "core.settings.local")
    os.environ.setdefault("DJANGO_SECRET_KEY", "walk-scope-not-a-secret")
    os.environ.setdefault("DATABASE_URL", "postgres://walk:walk@127.0.0.1:5432/walk")
    sys.path.insert(0, str(ROOT))
    import django

    django.setup()


_ROUTES: list[dict] | None = None


def routes() -> list[dict]:
    """Every page route: {"regex": a JavaScript pattern over the path without its first '/',
    "file": the view's module as a file path, "app": its app}."""
    global _ROUTES
    if _ROUTES is not None:
        return _ROUTES
    _django()
    from django.urls import URLResolver, get_resolver

    found = []

    def walk(patterns, prefix: str) -> None:
        for p in patterns:
            rx = p.pattern.regex.pattern.lstrip("^")
            if isinstance(p, URLResolver):
                walk(p.url_patterns, prefix + rx)
                continue
            view = getattr(p.callback, "view_class", p.callback)
            module = view.__module__
            found.append(
                {
                    "regex": to_js("^" + prefix + rx),
                    "file": module.replace(".", "/") + ".py",
                    "app": module.split(".")[0],
                }
            )

    walk(get_resolver().url_patterns, "")
    _ROUTES = found
    return found


def to_js(regex: str) -> str:
    """A Django route's Python regex as a JavaScript one: no named groups (the same name can
    appear twice once prefixes are joined), \\Z as $."""
    return re.sub(r"\(\?P<\w+>", "(?:", regex).replace(r"\Z", "$")


def flows_for(scope: dict) -> list[str]:
    """The flows the plan needs: its own, and every flow that opens a page whose view module
    changed itself or through a template (not one only reached through an import: a flow takes
    minutes, and the nightly walk runs them all)."""
    want = set(scope["flows"])
    direct = set(scope.get("flow_modules", []))
    pages = [re.compile(r["regex"]) for r in routes() if r["file"] in direct]
    for f in sorted((ROOT / "regression" / "flows").glob("*.flow.js")):
        text = f.read_text(encoding="utf-8")
        key = re.search(r"key:\s*'([a-z0-9_]+)'", text)
        if not key or key.group(1) in want:
            continue
        for path in re.findall(r"""['`](/[a-z0-9_/${}.-]*)['`?]""", text):
            path = re.sub(r"\$\{[^}]*\}", "1", path).lstrip("/")
            if any(p.match(path) for p in pages):
                want.add(key.group(1))
                break
    return sorted(want)


def page_routes(scope: dict) -> list[dict]:
    modules, apps = set(scope["modules"]), set(scope["apps"])
    return [r for r in routes() if r["file"] in modules or r["app"] in apps]


def full_scope(scope: dict) -> dict:
    """The plan with what walkthrough.js and run.py read: the pages' patterns and the flows."""
    pages = sorted({r["regex"] for r in page_routes(scope)})
    if scope["home"] or pages:
        pages = sorted({*pages, "^$"})  # every role's home page is always walked with the rest
    return {**scope, "pages": pages, "flows": flows_for(scope)}


def main(argv: list[str]) -> int:
    if argv[:1] == ["plan"]:
        print(
            json.dumps(plan(changed_files(argv[1] if len(argv) > 1 else "origin/main")), indent=1)
        )
        return 0
    if argv[:1] == ["write"] and len(argv) >= 2:
        scope = full_scope(plan(changed_files(argv[2] if len(argv) > 2 else "origin/main")))
        Path(argv[1]).write_text(json.dumps(scope, indent=1), encoding="utf-8")
        print(
            f"walk scope: {len(scope['pages'])} page pattern(s), {len(scope['flows'])} flow(s), "
            f"guides {'on' if scope['guides'] else 'off'}"
        )
        for line in scope["why"][:60]:
            print(f"  {line}")
        return 0
    print(__doc__.split("\n\n")[0])
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
