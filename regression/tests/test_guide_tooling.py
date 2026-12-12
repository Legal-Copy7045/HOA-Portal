"""0.100.0 review: the guide pictures' tooling keeps its own secrets file and
switches features on only on a regression database."""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "regression"))

from regression import page_setup  # noqa: E402


def test_each_run_keeps_its_own_secrets_file():
    assert page_setup.secrets_name("/x/walk-sessions.json") == "walk-secrets.json"
    assert page_setup.secrets_name("/x/guide-sessions.json") == "guide-sessions-secrets.json"


def test_the_guide_scene_refuses_a_database_that_is_not_a_regression_one():
    source = (ROOT / "regression" / "page_setup.py").read_text()
    body = source.split("def guide_scene", 1)[1].split("\ndef ", 1)[0]
    assert 'startswith("hoa_reg")' in body
    assert body.index("startswith") < body.index("set_feature")


def test_the_manifest_is_stamped_only_when_every_check_passed():
    source = (ROOT / "regression" / "run.py").read_text()
    body = source.split("def guide_pictures_cmd", 1)[1].split("\ndef ", 1)[0]
    assert "if failed and not check_only:" in body
    assert body.index("if failed and not check_only:") < body.index("guide_pictures.save(")
