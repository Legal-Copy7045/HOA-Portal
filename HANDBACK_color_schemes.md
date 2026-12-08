# Handback: color schemes, light/dark mode, site default scheme and the leaf in each scheme (D182, b085)

Branch `claude/b085-color-schemes`, rebased on origin/main 0.84.0. No PR. VERSION, CHANGELOG.md, CLAUDE.md, regression/ids/*, regression/manual.yaml and RUNS.md are untouched. Reworked to the owner's final decision relayed by the coordinator.

## What it is now

- **Schemes** (`core/palettes.py`, Python data; `static/css/schemes.css` generated): Oak Green (today's green, unchanged), Creek Blue #1D4F91, Slate #334155, Teal #0F5E63, Walnut #6B4423, Rose #8C3B5A, High contrast. Each in light and dark; the five new ones are derived from their accent (tints, shades, a lighter dark-mode accent) and checked for AA. No red, orange, amber or purple accent (Walnut is a dark brown; Rose is kept apart from the danger red and Board purple by a hue test).
- **Personal choice** kept: My profile, Appearance (Mode System/Light/Dark and Scheme or "Site default"), every role, saved per login, drawn server-side on `<html data-theme data-scheme>`, live preview.
- **Site default scheme replaces the community-wide default:** production Oak Green; the development site and the test box Creek Blue. A sysadmin of that site can change it (System status, Site color scheme, `site_scheme.manage`), audited by setting name (`core.site_scheme_changed`: setting, environment, scheme key). Stored in `core.EnvironmentAppearance`, read only where the row's fingerprint matches this server (keyed hash of the Django secret and the environment), so "Send a copy to the test box" and a backup restore never carry production's choice over; the masker drops the table. Test covers copy and restore. Read through a 30 s per-process cache (no query per page). The Community setup wizard's Branding step names it (guard test).
- **Tab tint kept per site:** the development site (amber) and the test box (red) tint the toolbar color (`theme-color`) and put a dot on the tab icon; the live portal has none. **Removed:** the colored bar (`.site-bar`), its label and its settings page. The test box's red banner is exactly main's markup (a test compares it character for character).
- **Leaf in each scheme:** `static/img/schemes/<scheme>/` has `logo.svg`, `favicon.svg`, `logo.png` (512), `apple-touch-icon.png` (180), `icon-192.png`, `icon-512.png`, `icon-maskable-512.png`, drawn by `scripts/make_scheme_icons.py` (Pillow; no cairosvg or rsvg here), regenerable. Header logo and tab icon (`/scheme-icon.svg`) follow the person's scheme (an uploaded logo stays as uploaded); the PWA manifest, its icons, `theme_color` and the home-screen icon follow the site default (the test box installs the blue icon); PDFs, emails and letters keep the Oak Green letterhead. `core/tests/test_scheme_icons.py` checks every scheme has every file (size and accent), that the files match the script's SVG output, that the linked icons resolve, and the manifest/favicon behavior.
- Not an elevated action: nothing is on the Approval rules page.

## Tiles, light and dark

![All scheme tiles](HANDBACK_color_schemes_shots/tiles.jpg)

## Each scheme (a real page's own stylesheet with sample components, desktop width)

These are rendered from `site.css` + `schemes.css` with a sample dashboard card, not from a live site (this session could not stand the full demo up again after the rework in the time available).

### Oak Green

| Light | Dark |
|---|---|
| ![Oak Green light](HANDBACK_color_schemes_shots/oak-light.jpg) | ![Oak Green dark](HANDBACK_color_schemes_shots/oak-dark.jpg) |

### Creek Blue

| Light | Dark |
|---|---|
| ![Creek Blue light](HANDBACK_color_schemes_shots/creek-light.jpg) | ![Creek Blue dark](HANDBACK_color_schemes_shots/creek-dark.jpg) |

### Slate

| Light | Dark |
|---|---|
| ![Slate light](HANDBACK_color_schemes_shots/slate-light.jpg) | ![Slate dark](HANDBACK_color_schemes_shots/slate-dark.jpg) |

### Teal

| Light | Dark |
|---|---|
| ![Teal light](HANDBACK_color_schemes_shots/teal-light.jpg) | ![Teal dark](HANDBACK_color_schemes_shots/teal-dark.jpg) |

### Walnut

| Light | Dark |
|---|---|
| ![Walnut light](HANDBACK_color_schemes_shots/walnut-light.jpg) | ![Walnut dark](HANDBACK_color_schemes_shots/walnut-dark.jpg) |

### Rose

| Light | Dark |
|---|---|
| ![Rose light](HANDBACK_color_schemes_shots/rose-light.jpg) | ![Rose dark](HANDBACK_color_schemes_shots/rose-dark.jpg) |

### High contrast

| Light | Dark |
|---|---|
| ![High contrast light](HANDBACK_color_schemes_shots/contrast-light.jpg) | ![High contrast dark](HANDBACK_color_schemes_shots/contrast-dark.jpg) |


## Tests and checks

(see the end of this file)

## For the integrator

- Migrations: `accounts/0017_user_color_scheme_user_theme_mode`, `core/0040_environmentappearance` (depends on core 0038; point it at 0.85.0's core 0039 when that lands). The community migration from the first version is gone (the model field was removed).
- Existing tests changed because behavior moved: `test_board_cues`, `test_modes_review` (dark board tokens now palette data), `community/tests/test_authorization.py` (sysadmin's `site_scheme.manage`), `core/role_map.py`, `core/keep_config.py`, url matrix (`site_scheme`; public `scheme_favicon`; own-account `appearance_save`). `conftest.py` has an autouse fixture clearing the site-scheme cache between tests.
