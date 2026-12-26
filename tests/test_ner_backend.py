"""F-08: the optional NER backend falls back cleanly and, when present, only vetoes."""
import sys
import types

from core import ner


def test_off_means_no_backend(monkeypatch):
    monkeypatch.setenv("STRADA_NER_BACKEND", "off")
    ner.reset()
    assert not ner.available() and ner.persons("Marie Curie met Pierre") is None and ner.is_person("Marie Curie") is None
    ner.reset()


def test_spacy_backend_is_used_when_installed(monkeypatch):
    class Ent:
        def __init__(self, text, label):
            self.text, self.label_ = text, label

    class Doc:
        def __init__(self, text):
            self.ents = [Ent("Marie Curie", "PER")] if "Marie Curie" in text else [Ent("Data Office", "ORG")]

    fake = types.ModuleType("spacy")
    fake.load = lambda name: Doc
    monkeypatch.setitem(sys.modules, "spacy", fake)
    monkeypatch.setenv("STRADA_NER_BACKEND", "spacy")
    ner.reset()
    try:
        assert ner.status()["backend"] == "spacy"
        assert ner.persons("Marie Curie leads the programme") == ["Marie Curie"]
        assert ner.is_person("Marie Curie") is True and ner.is_person("Data Office") is False
    finally:
        ner.reset()


def test_register_people_honours_a_veto(monkeypatch):
    from packages.documents.services import metadata_hints_service as mh
    monkeypatch.setattr(ner, "is_person", lambda name, context="": False)
    assert mh.looks_like_person("Jean Dupont")              # the heuristic alone would accept it

    class Doc:
        project_id, id, title, filename = 1, 1, "t", "t"

    class Q:
        def filter(self, *a):
            return self

        def all(self):
            return []

    class DB:
        def query(self, *a):
            return Q()

    monkeypatch.setattr(mh, "match_org_unit", lambda *a: None)
    assert mh.register_people(DB(), Doc(), ["Jean Dupont"]) == []
