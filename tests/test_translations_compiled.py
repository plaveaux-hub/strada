"""A clone of the repository has no compiled catalogue: STRADA builds it (25 December 2026)."""
import os
import shutil

from core import i18n


def test_missing_or_old_catalogue_is_compiled(tmp_path, monkeypatch):
    folder = tmp_path / "de" / "LC_MESSAGES"
    folder.mkdir(parents=True)
    shutil.copy(os.path.join(i18n.LOCALES_DIR, "de", "LC_MESSAGES", "messages.po"), folder / "messages.po")
    monkeypatch.setattr(i18n, "LOCALES_DIR", str(tmp_path))
    i18n._load_translation.cache_clear()
    try:
        assert i18n.get_translator("de")("Data Capabilities") == "Datenfähigkeiten"
        mo = folder / "messages.mo"
        os.utime(mo, (1, 1))
        i18n._load_translation.cache_clear()
        i18n.get_translator("de")
        assert mo.stat().st_mtime > 1
    finally:
        i18n._load_translation.cache_clear()


def test_no_source_falls_back_to_english(tmp_path, monkeypatch):
    monkeypatch.setattr(i18n, "LOCALES_DIR", str(tmp_path))
    i18n._load_translation.cache_clear()
    try:
        assert i18n.get_translator("fr")("Save") == "Save"
    finally:
        i18n._load_translation.cache_clear()
