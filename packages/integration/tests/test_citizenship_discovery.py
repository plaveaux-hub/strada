"""Data Citizenship discovery: recognition (NER) on the whole corpus, LLM qualification, resolution.

The recognition cases below are deliberately NOT in the Petronor test corpus style: name orders,
particles, initials, civilities, e-mails and roles without names that a real corpus contains.
"""
import json
import time
from unittest import mock

import pytest

from core.models import DocumentPassage, Project, ProjectDocument, User
from packages.stakeholders.services import citizenship_discovery_service as cd
from packages.stakeholders.services import ner_service as ner

HARD_CASES = [
    ("BEKKERS Laurent assure la direction des opérations.", "BEKKERS Laurent"),
    ("La note a été validée par Mme de La Fontaine.", "Mme de La Fontaine"),
    ("Pieter van der Berg leads the data office.", "Pieter van der Berg"),
    ("Validé par J. Elorza Ibarra.", "J. Elorza Ibarra"),
    ("Contact: Dr. O'Neill.", "Dr. O'Neill"),
    ("María José García-López es la responsable de datos.", "María José García-López"),
    ("Approuvé par DUPONT J.", "DUPONT J."),
    ("Signé : P. Marchand", "P. Marchand"),
    ("J.-B. Moreau a démissionné.", "J.-B. Moreau"),
]


# One sentence per interface language, each with the name forms of that language.
MULTILINGUAL = [
    ("nl", "Het rapport is goedgekeurd door dhr. Jan de Vries en mevr. Anke van den Berg, hoofd van de data-afdeling.",
     {"Jan de Vries", "Anke van den Berg"}),
    ("de", "Die Freigabe erfolgte durch Herr Dr. Klaus von der Heide; Leiterin der IT ist Frau Müller-Lüdenscheidt.",
     {"Herr Dr. Klaus von der Heide", "Frau Müller-Lüdenscheidt"}),
    ("es", "Aprobado por D. José Luis Rodríguez Zapatero y por la jefa de datos, Dña. María del Carmen Pérez.",
     {"D. José Luis Rodríguez Zapatero", "Dña. María del Carmen Pérez"}),
    ("it", "Approvato dal Dott. Giovanni Della Valle e dalla Sig.ra Chiara De Luca, responsabile dei dati.",
     {"Dott. Giovanni Della Valle", "Sig.ra Chiara De Luca"}),
    ("pt", "Aprovado pelo Eng. João Pedro dos Santos e pela Dra. Ana Lúcia da Silva, diretora de dados.",
     {"Eng. João Pedro dos Santos", "Dra. Ana Lúcia da Silva"}),
    ("en", "Approved by Mr. James O'Connor and Mary-Ann McDonald, head of data governance.",
     {"Mr. James O'Connor", "Mary-Ann McDonald"}),
    ("fr", "Validé par M. Jean-Pierre de La Tour d'Auvergne et Mme Ève Lefèvre, directrice des données.",
     {"M. Jean-Pierre de La Tour d'Auvergne", "Mme Ève Lefèvre"}),
]


@pytest.fixture
def patterns_only(monkeypatch):
    monkeypatch.setenv("STRADA_NER_BACKENDS", "patterns")


@pytest.mark.parametrize("text,expected", HARD_CASES)
def test_pattern_recognition_covers_unusual_name_forms(patterns_only, text, expected):
    found = [m.text for m in ner.detect_mentions(text, "fr") if m.kind == "person"]
    assert expected in found, found


@pytest.mark.parametrize("lang,text,expected", MULTILINGUAL)
def test_every_interface_language(patterns_only, lang, text, expected):
    from core.pipeline.format_service import detect_language
    assert detect_language(text).primary == lang
    mentions = ner.detect_mentions(text, lang)
    assert expected <= {m.text for m in mentions if m.kind == "person"}
    assert any(m.kind == "function" for m in mentions)


def test_a_title_after_a_name_is_not_part_of_it(patterns_only):
    assert [m.text for m in ner.detect_mentions("Laurent Bekkers Directeur Général a signé.", "fr") if m.kind == "person"] == ["Laurent Bekkers"]


def test_passages_without_a_name_but_with_a_role_or_email_are_kept(patterns_only):
    kinds = lambda t: {m.kind for m in ner.detect_mentions(t, "fr")}
    assert "function" in kinds("la directrice des systèmes d'information pilote le projet.")
    assert "email" in kinds("Envoyé par l.bekkers@petronor.fr")
    assert ner.detect_mentions("En mars 2025, le taux atteint 88 %.", "fr") == []


def test_spacy_backend_when_a_model_is_installed(monkeypatch):
    monkeypatch.setenv("STRADA_NER_BACKENDS", "spacy")
    if ner._spacy("fr") is None:
        pytest.skip("no spaCy French model installed")
    found = {m.text for m in ner.detect_mentions("Le comité est présidé par Philippe Marchand ; Isabelle Deschamps présente le budget.", "fr")}
    assert {"Philippe Marchand", "Isabelle Deschamps"} <= found


def test_missing_models_never_break_recognition(monkeypatch):
    monkeypatch.setenv("STRADA_NER_BACKENDS", "gliner,spacy,patterns")
    with mock.patch.object(ner, "_gliner", return_value=None), mock.patch.object(ner, "_spacy", return_value=None):
        assert [m.text for m in ner.detect_mentions("Signé : P. Marchand", "fr")] == ["P. Marchand"]


def test_resolution_merges_only_what_is_certain():
    items = [
        {"name": "Laurent Bekkers", "kind": "person", "job_title": "COO", "data_role": "Data Owner"},
        {"name": "BEKKERS Laurent", "kind": "person"},                 # same tokens → merged
        {"name": "L. Bekkers", "kind": "person"},                      # probable → flagged, not merged
        {"name": "Sébastien Moreau", "kind": "person"},
        {"name": "Stéphane Moreau", "kind": "person"},                 # two people → neither merged nor flagged
        {"name": "Javier Elorza", "kind": "person"},
        {"name": "Javier Elorza Ibarra", "kind": "person"},            # flagged
        {"name": "Saudi Aramco", "kind": "team", "internal": False},   # external → dropped
        {"name": "Direction Financière", "kind": "team"},
    ]
    out = {s["full_name"]: s for s in cd.resolve(items)}
    assert out["Laurent Bekkers"]["mentions"] == 2 and out["Laurent Bekkers"]["job_title"] == "COO"
    assert "BEKKERS Laurent" not in out and "Saudi Aramco" not in out and "Direction Financière" in out
    assert "Laurent Bekkers" in out["L. Bekkers"]["possible_duplicates"] and out["L. Bekkers"]["_default_unchecked"]
    assert not out["Laurent Bekkers"]["_default_unchecked"]
    assert out["Sébastien Moreau"]["possible_duplicates"] == [] and out["Stéphane Moreau"]["possible_duplicates"] == []
    assert "Javier Elorza Ibarra" in out["Javier Elorza"]["possible_duplicates"]


def test_batches_carry_the_detected_names_and_stay_bounded(patterns_only):
    passages = cd.recognise([{"id": i, "doc": "Doc", "section": "", "text": "Philippe Marchand préside le comité. " * 40}
                             for i in range(10)] + [{"id": 99, "doc": "Doc", "section": "", "text": "1 000 t/j"}])
    assert len(passages) == 10
    batches = cd.make_batches(passages)
    assert all("Detected: Philippe Marchand" in b for b in batches)
    assert all(len(b) <= cd.BATCH_CHARS + 200 for b in batches)


def _project(db, people, per_doc=12):
    user = db.query(User).first()
    p = Project(name="Citizenship discovery " + str(time.time()))
    db.add(p)
    db.commit()
    for i, name in enumerate(people):
        d = ProjectDocument(project_id=p.id, uploaded_by=user.id, filename=f"d{i}.docx", title=f"Doc {i}", status="analysed")
        db.add(d)
        db.commit()
        for j in range(per_doc):                     # the former scan stopped after 60 passages
            db.add(DocumentPassage(document_id=d.id, page_number=1,
                                   content=(f"{name} est responsable du domaine {j}. " if j == per_doc - 1 else "texte sans nom. ") * 30))
    db.commit()
    return p


def _wait(client, pid, job):
    for _ in range(200):
        job = client.get(f"/projects/{pid}/citizenship/initialize/{job['job_id']}").json()
        if job["status"] != "running":
            return job
        time.sleep(0.05)
    return job


PEOPLE = ["Philippe Marchand", "BEKKERS Laurent", "Mme de La Fontaine", "Pieter van der Berg",
          "J. Elorza Ibarra", "María José García-López", "Thomas Vandenberghe", "Didier Haquette"]


def test_discovery_reads_every_document_and_qualifies(auth_client, db_session, patterns_only):
    p = _project(db_session, PEOPLE)

    def fake_llm(payload, **kw):
        text = payload["messages"][0]["content"]
        found = [{"name": n, "kind": "person", "internal": True, "data_role": "Other", "quote": n} for n in PEOPLE if n in text]
        found.append({"name": "Bureau Veritas", "kind": "team", "internal": False})
        return {"content": [{"text": json.dumps({"people": found})}]}

    with mock.patch("core.pipeline._anthropic.llm_call", side_effect=fake_llm), \
         mock.patch("api.routes.projects_pkg.citizenship.get_api_key", return_value="k"):
        r = auth_client.post(f"/projects/{p.id}/citizenship/initialize")
        assert r.status_code == 200, r.text
        job = _wait(auth_client, p.id, r.json())
    assert job["status"] == "done" and job["qualified"] and job["passages_scanned"] == len(PEOPLE)
    assert {s["full_name"] for s in job["suggestions"]} == set(PEOPLE)


def test_discovery_without_an_llm_returns_the_recognised_people(auth_client, db_session, patterns_only):
    p = _project(db_session, PEOPLE[:4])
    with mock.patch("api.routes.projects_pkg.citizenship.get_api_key", return_value=None):
        job = _wait(auth_client, p.id, auth_client.post(f"/projects/{p.id}/citizenship/initialize").json())
    names = {s["full_name"] for s in job["suggestions"]}
    assert job["status"] == "done" and not job["qualified"]
    assert set(PEOPLE[:4]) <= names
