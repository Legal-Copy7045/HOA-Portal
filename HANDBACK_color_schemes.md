# Handback: color schemes, light/dark mode and environment colors (D182, b085)

Branch `claude/b085-color-schemes` (from origin/main 0.83.0). Nothing merged, no PR. VERSION, CHANGELOG.md, CLAUDE.md, regression/ids/*, regression/manual.yaml and RUNS.md are untouched; proposals are in `HANDBACK_color_schemes_ids.yaml`.

## What was built

- **My profile, Appearance** (every signed-in role): Mode (System default, Light, Dark) and Color scheme (Community green, Blue, Slate, Plum, Teal, High contrast, or "Community default"). Saved on the login (`User.theme_mode`, `User.color_scheme`, accounts migration 0017), written by the server on `<html data-theme data-scheme>` (System writes no theme, the stylesheet follows the device), so no flash. Live preview as you choose (`static/js/appearance.js`, no inline script). Not audited (a display choice, like D116).
- **Settings, Look and features, Colors** (board, `appearance.manage`, one board member): the community default for new and unset logins and for the sign-in pages (`CommunityProfile.default_color_scheme`, community migration 0045). Audited as `community.color_scheme_default_changed` (setting name and palette key only).
- **System status, Environment colors** (sysadmin, `environment.colors`): bar color and optional label per site. Production none; development amber "Development site"; test box red "TEST — not the live portal" with today's explanation (it can change color and take a label, never go away). Bar on every page above every scheme, browser tab `theme-color`, tinted tab icon (`/environment-icon.svg`). Audited as `core.environment_appearance_changed` (setting, environment, color key; a label's text is not logged).
- **Palettes are data** (`core/palettes.py`); `static/css/schemes.css` is generated from it; the portal had no dark theme before, so the dark forms are new (the three device-only dark rules in `site.css` moved into the generated file; everything else in `site.css` is untouched except the appended chooser rules). Rules that draw the accent as text get their dark form automatically (the generator reads `site.css`).
- Status colors and Board purple are one set per mode, shared by every palette (High contrast darkens the same hues). PDFs, emails and letters are unaffected; sign-in pages use the community default in System mode.

## Copy and restore safety (D132)

The environment color is stored in `core.EnvironmentAppearance` and read **only where the row's `instance` equals a keyed hash of this server's own Django secret and its environment**. A database copy ("Send a copy to the test box") or a backup restore carries production's row, but the test box ignores it and shows its own default; the masker also drops the table. Trade-off: after a restore the test box shows its red default until a sysadmin picks again (never production's color), and rotating a server's Django secret does the same. The bar is read through a 30-second per-process cache (no query per page; query budgets unchanged); a change on one process shows on another within 30 s.

## Accessibility

`core/tests/test_palettes.py` computes WCAG contrast for every palette in light and dark: text 4.5:1 (ink, secondary, muted, accent text, button text on the accent fills, sidebar text, status text, Board ink), interface parts 3:1 (focus ring, accent fills, danger), and the environment bar text. It also fails when `schemes.css` is stale and when a `site.css` rule that draws the accent as text lacks its dark form. Focus rings follow the palette (`--focus`).

## Approval rules page

**None of these settings is an elevated action.** The personal choice, the community default and the environment color never loosen or tighten security, so nothing joins the Approval rules page (D181).

## Tests, lint, regression ci

- `pytest core accounts community` (fresh databases, 3 workers): **9108 passed, 6 skipped, 2 failed**. The two failures (`core/tests/test_install_progress.py`: Ctrl-C and signal-trap tests of the install shell script) come from how this session's shell ignores SIGINT; they touch no code of this change.
- New: `core/tests/test_palettes.py` (18) and `core/tests/test_appearance.py` (41), one wizard test, url matrix entries.
- `python3 regression/run.py --stage ci`: **14 pass, 0 fail**. `ruff check` / `ruff format --check` clean for everything touched (one pre-existing E501 in `community/tests/test_config_transfer.py` on main).

## Notes for the integrator

- Migrations: `accounts/0017`, `community/0045`, `core/0038` (renumber at integration).
- Existing tests changed because behavior moved: `test_board_cues` and `test_modes_review` (dark board tokens now in the palettes data), `test_admin_menu_078` (Colors tile), `community/tests/test_authorization.py` (sysadmin's `environment.colors`), `core/role_map.py` labels, `core/keep_config.py` (the table is kept with server settings), url matrix (`appearance_save`, `color_settings`, `environment_colors`, public `environment_favicon`).
- CSS classes for the bar are `.site-bar.bar-<color>` (a class named `.env-…` trips the D117 scan for `.env`); the test box keeps `test-env-banner` and its test id.
- `community/tests/test_config_transfer.py:32` has a pre-existing E501 on main.

## Screenshots (Playwright, demo data, fictional)

The Appearance card on My profile, each palette in light and dark, on a desktop (1280 px) and a phone (390 px). The page is the development site (amber bar).

### Community green

| Desktop light | Desktop dark |
|---|---|
| ![Community green light desktop](HANDBACK_color_schemes_shots/community-light-desktop.jpg) | ![Community green dark desktop](HANDBACK_color_schemes_shots/community-dark-desktop.jpg) |

| Phone light | Phone dark |
|---|---|
| ![Community green light phone](HANDBACK_color_schemes_shots/community-light-phone.jpg) | ![Community green dark phone](HANDBACK_color_schemes_shots/community-dark-phone.jpg) |

### Blue

| Desktop light | Desktop dark |
|---|---|
| ![Blue light desktop](HANDBACK_color_schemes_shots/blue-light-desktop.jpg) | ![Blue dark desktop](HANDBACK_color_schemes_shots/blue-dark-desktop.jpg) |

| Phone light | Phone dark |
|---|---|
| ![Blue light phone](HANDBACK_color_schemes_shots/blue-light-phone.jpg) | ![Blue dark phone](HANDBACK_color_schemes_shots/blue-dark-phone.jpg) |

### Slate

| Desktop light | Desktop dark |
|---|---|
| ![Slate light desktop](HANDBACK_color_schemes_shots/slate-light-desktop.jpg) | ![Slate dark desktop](HANDBACK_color_schemes_shots/slate-dark-desktop.jpg) |

| Phone light | Phone dark |
|---|---|
| ![Slate light phone](HANDBACK_color_schemes_shots/slate-light-phone.jpg) | ![Slate dark phone](HANDBACK_color_schemes_shots/slate-dark-phone.jpg) |

### Plum

| Desktop light | Desktop dark |
|---|---|
| ![Plum light desktop](HANDBACK_color_schemes_shots/plum-light-desktop.jpg) | ![Plum dark desktop](HANDBACK_color_schemes_shots/plum-dark-desktop.jpg) |

| Phone light | Phone dark |
|---|---|
| ![Plum light phone](HANDBACK_color_schemes_shots/plum-light-phone.jpg) | ![Plum dark phone](HANDBACK_color_schemes_shots/plum-dark-phone.jpg) |

### Teal

| Desktop light | Desktop dark |
|---|---|
| ![Teal light desktop](HANDBACK_color_schemes_shots/teal-light-desktop.jpg) | ![Teal dark desktop](HANDBACK_color_schemes_shots/teal-dark-desktop.jpg) |

| Phone light | Phone dark |
|---|---|
| ![Teal light phone](HANDBACK_color_schemes_shots/teal-light-phone.jpg) | ![Teal dark phone](HANDBACK_color_schemes_shots/teal-dark-phone.jpg) |

### High contrast

| Desktop light | Desktop dark |
|---|---|
| ![High contrast light desktop](HANDBACK_color_schemes_shots/contrast-light-desktop.jpg) | ![High contrast dark desktop](HANDBACK_color_schemes_shots/contrast-dark-desktop.jpg) |

| Phone light | Phone dark |
|---|---|
| ![High contrast light phone](HANDBACK_color_schemes_shots/contrast-light-phone.jpg) | ![High contrast dark phone](HANDBACK_color_schemes_shots/contrast-dark-phone.jpg) |


## Telling the sites apart (same login, any scheme)

**community, light**

| Production (no bar) | Development site | Test box |
|---|---|---|
| ![](HANDBACK_color_schemes_shots/production-community-light-desktop.jpg) | ![](HANDBACK_color_schemes_shots/development-community-light-desktop.jpg) | ![](HANDBACK_color_schemes_shots/test-community-light-desktop.jpg) |
| ![](HANDBACK_color_schemes_shots/production-community-light-phone.jpg) | ![](HANDBACK_color_schemes_shots/development-community-light-phone.jpg) | ![](HANDBACK_color_schemes_shots/test-community-light-phone.jpg) |

**contrast, dark**

| Production (no bar) | Development site | Test box |
|---|---|---|
| ![](HANDBACK_color_schemes_shots/production-contrast-dark-desktop.jpg) | ![](HANDBACK_color_schemes_shots/development-contrast-dark-desktop.jpg) | ![](HANDBACK_color_schemes_shots/test-contrast-dark-desktop.jpg) |
| ![](HANDBACK_color_schemes_shots/production-contrast-dark-phone.jpg) | ![](HANDBACK_color_schemes_shots/development-contrast-dark-phone.jpg) | ![](HANDBACK_color_schemes_shots/test-contrast-dark-phone.jpg) |

**plum, light**

| Production (no bar) | Development site | Test box |
|---|---|---|
| ![](HANDBACK_color_schemes_shots/production-plum-light-desktop.jpg) | ![](HANDBACK_color_schemes_shots/development-plum-light-desktop.jpg) | ![](HANDBACK_color_schemes_shots/test-plum-light-desktop.jpg) |
| ![](HANDBACK_color_schemes_shots/production-plum-light-phone.jpg) | ![](HANDBACK_color_schemes_shots/development-plum-light-phone.jpg) | ![](HANDBACK_color_schemes_shots/test-plum-light-phone.jpg) |

