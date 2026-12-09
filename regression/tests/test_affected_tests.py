"""The "Affected tests first" selection (0.87.0, regression/tools/affected_tests.py):
a changed module selects the tests importing it (and through an app's services.py or
models.py), a changed template, URL name or text selects the tests naming it, an
empty diff or a missing git selects only the last run's failures, and the cap holds."""

from __future__ import annotations

import shutil
import subprocess  # nosec B404 - git in a throwaway repository
from pathlib import Path

import pytest

from regression.tools import affected_tests as at

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")

FILES = {
    "shop/__init__.py": "",
    "shop/helpers.py": "def price():\n    return 'Twelve dollars exactly'\n",
    "shop/services.py": "from shop.helpers import price\n",
    "shop/models.py": "",
    "shop/urls.py": 'urlpatterns = [path("x/", v, name="shop_basket")]\n',
    "shop/templates/shop/basket.html": "<h1>Basket</h1>\n",
    "shop/tests/__init__.py": "",
    "shop/tests/test_helpers.py": "from shop.helpers import price\ndef test_a(): pass\n",
    "shop/tests/test_services.py": "from shop import services\ndef test_b(): pass\ndef test_c(): pass\n",
    "shop/tests/test_pages.py": 'T = "shop/basket.html"\ndef test_d(): pass\n',
    "shop/tests/test_urls.py": 'N = "shop_basket"\ndef test_e(): pass\n',
    "shop/tests/test_text.py": 'S = "Twelve dollars exactly"\ndef test_f(): pass\n',
    "shop/tests/test_other.py": "def test_g(): pass\n",
}


def _git(root: Path, *args: str) -> None:
    subprocess.run(  # nosec B603 B607 - fixed git arguments
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
        cwd=root, check=True, capture_output=True, timeout=3 * 3600,
    )  # fmt: skip


@pytest.fixture
def repo(tmp_path):
    for rel, text in FILES.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    _git(tmp_path, "init", "-q", "-b", "main")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-q", "-m", "base")
    _git(tmp_path, "tag", "base")
    return tmp_path


def _change(root: Path, rel: str, text: str) -> None:
    (root / rel).write_text(text)
    _git(root, "commit", "-qam", "change")


def test_an_empty_diff_selects_only_the_last_runs_failures(repo):
    assert at.select(repo, "base", failed=[]) == []
    assert at.select(repo, "base", failed=["shop/tests/test_other.py::test_g"]) == [
        "shop/tests/test_other.py::test_g"
    ]


def test_without_git_or_a_base_nothing_but_the_failures_is_selected(repo, monkeypatch):
    _change(repo, "shop/helpers.py", "def price():\n    return 1\n")
    assert at.select(repo, None, failed=[]) == []
    assert at.select(repo, "no-such-ref", failed=[]) == []
    monkeypatch.setattr(at.shutil, "which", lambda name: None)
    assert at.select(repo, "base", failed=[]) == []
    assert at.select(repo, "base", failed=["a.py::t"]) == ["a.py::t"]


def test_a_changed_module_selects_its_importers_and_through_services(repo):
    _change(repo, "shop/helpers.py", "def price():\n    return 1\n")
    chosen = at.select(repo, "base", failed=[])
    assert "shop/tests/test_helpers.py" in chosen  # imports it
    assert "shop/tests/test_services.py" in chosen  # imports services.py, which imports it
    assert "shop/tests/test_other.py" not in chosen and "shop/tests/test_pages.py" not in chosen
    # The literal removed from helpers.py selects the test naming it.
    assert "shop/tests/test_text.py" in chosen


def test_a_changed_template_url_name_or_test_file_selects_those_tests(repo):
    _change(repo, "shop/templates/shop/basket.html", "<h1>Your basket</h1>\n")
    assert at.select(repo, "base", failed=[]) == ["shop/tests/test_pages.py"]
    _git(repo, "tag", "two")
    _change(repo, "shop/urls.py", 'urlpatterns = [path("y/", v, name="shop_basket")]\n')
    assert at.select(repo, "two", failed=[]) == ["shop/tests/test_urls.py"]
    _git(repo, "tag", "three")
    _change(repo, "shop/tests/test_other.py", "def test_g(): assert True\n")
    assert at.select(repo, "three", failed=["x.py::t"]) == ["x.py::t", "shop/tests/test_other.py"]


def test_the_cap_is_respected_strongest_first(repo):
    _change(repo, "shop/helpers.py", "def price():\n    return 1\n")
    failed = [f"f.py::t{i}" for i in range(3)]
    assert at.select(repo, "base", cap=2, failed=failed) == failed[:2]
    capped = at.select(repo, "base", cap=4, failed=failed)
    assert capped[:3] == failed and len(capped) == 4  # one one-test file fits, not more
    assert capped[3] == "shop/tests/test_helpers.py"


def test_the_command_prints_one_argument_per_line(repo, capsys):
    _change(repo, "shop/templates/shop/basket.html", "<h1>Your basket</h1>\n")
    assert at.main(["--root", str(repo), "--base", "base"]) == 0
    assert capsys.readouterr().out.splitlines()[-1] == "shop/tests/test_pages.py"
