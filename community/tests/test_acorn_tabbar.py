"""Acorn as a tab in the phone's bottom bar (owner 2026-12-18: "The button still blocks other
buttons underneath - do you have suggestions on other ways to show him without him blocking the
page?"). On a phone he is a tab beside Dashboard, Pay, Votes and Menu and never covers the page;
on a wider screen the floating button stays. Checked in a browser at 390 px and 1280 px."""

from __future__ import annotations

from pathlib import Path

from django.conf import settings

JS = Path(settings.BASE_DIR, "static/js/assistant.js").read_text()
CSS = Path(settings.BASE_DIR, "static/css/site.css").read_text()


def test_the_script_adds_an_acorn_tab_before_menu_that_opens_the_panel():
    assert 'document.querySelector(".tabbar")' in JS
    assert 'tab.setAttribute("aria-controls", "assistant-panel")' in JS
    assert 'tab.setAttribute("data-testid", "assistant-tab")' in JS
    assert "bar.insertBefore(tab, menu)" in JS
    assert 'if (tab) tab.addEventListener("click"' in JS
    assert 'if (tab) tab.setAttribute("aria-expanded", "true")' in JS
    assert "opener().focus()" in JS  # focus goes back to whichever opened him


def test_on_a_phone_the_floating_button_gives_way_to_the_tab():
    phone = CSS[CSS.index(".tabbar .tab-acorn { display: none; }") :]
    assert "@media (max-width: 760px)" in phone[:80]
    assert "html.acorn-in-tabbar button.assistant-fab { display: none; }" in phone
    assert ".tabbar .tab-acorn { display: flex;" in phone


def test_the_tab_copies_his_face_as_markup_not_text():
    assert "port.appendChild(face.firstElementChild.cloneNode(true))" in JS
    # D-HELPERS: the tab says the helper's name (Acorn when the button has none).
    assert 'words.textContent = button.getAttribute("data-helper-name") || "Acorn"' in JS
    assert "innerHTML" not in JS
