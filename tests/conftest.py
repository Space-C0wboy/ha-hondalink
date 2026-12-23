"""Give Home Assistant the custom_components/hondalink layout that HACS installs."""

import importlib
import shutil
import sys
import tempfile
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[1]
_LAYOUT = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
_TARGET = Path(_LAYOUT.name) / "custom_components" / "hondalink"
_TARGET.mkdir(parents=True)
for _file in (*_ROOT.glob("*.py"), _ROOT / "manifest.json"):
    shutil.copy(_file, _TARGET)
shutil.copytree(_ROOT / "translations", _TARGET / "translations")
sys.path.insert(0, _LAYOUT.name)
# Import now: the test plugin ships its own custom_components package, which would win later.
importlib.import_module("custom_components.hondalink")


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """Let Home Assistant load custom_components/hondalink in every test."""
    yield
