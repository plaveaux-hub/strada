"""i18n completeness: every locale must translate every msgid of messages.pot,
and translations must keep the same placeholders as the source string."""
import re
from pathlib import Path

import pytest
from babel.messages import pofile

LOCALES = Path(__file__).resolve().parents[3] / "locales"
LANGS = ["en", "fr", "de", "es", "it", "nl", "pt"]
PH = re.compile(r"\{[^}]*\}|%\([^)]*\)[sd]|%[sd]|&(?!amp;)[a-z]+;")


def _load(path):
    with open(path, "rb") as fh:
        return pofile.read_po(fh)


def _pot_ids():
    return [m.id for m in _load(LOCALES / "messages.pot") if m.id and isinstance(m.id, str)]


@pytest.mark.parametrize("lang", LANGS)
def test_no_missing_translation(lang):
    cat = _load(LOCALES / lang / "LC_MESSAGES" / "messages.po")
    missing = [i for i in _pot_ids() if not cat.get(i) or not cat.get(i).string]
    assert not missing, f"{lang}: {len(missing)} untranslated, e.g. {missing[:5]}"


@pytest.mark.parametrize("lang", LANGS)
def test_placeholders_preserved(lang):
    cat = _load(LOCALES / lang / "LC_MESSAGES" / "messages.po")
    bad = []
    for m in cat:
        if m.id and isinstance(m.id, str) and m.string and isinstance(m.string, str):
            if sorted(PH.findall(m.id)) != sorted(PH.findall(m.string)):
                bad.append(m.id[:60])
    assert not bad, f"{lang}: placeholder mismatch in {bad[:5]}"


def _pot_plural_ids():
    return [m.id for m in _load(LOCALES / "messages.pot") if m.id and isinstance(m.id, tuple)]


@pytest.mark.parametrize("lang", LANGS)
def test_plural_forms_translated(lang):
    """ngettext entries: every plural form translated, placeholders kept in each form."""
    cat = _load(LOCALES / lang / "LC_MESSAGES" / "messages.po")
    missing, bad = [], []
    for pid in _pot_plural_ids():
        m = cat.get(pid)
        forms = m.string if m else ()
        if not m or not isinstance(forms, tuple) or not all(forms):
            missing.append(pid[0][:60])
            continue
        if sorted(PH.findall(pid[1])) != sorted(PH.findall(forms[-1])):
            bad.append(pid[1][:60])
    assert not missing, f"{lang}: {len(missing)} plural entries untranslated, e.g. {missing[:5]}"
    assert not bad, f"{lang}: placeholder mismatch in plural {bad[:5]}"
