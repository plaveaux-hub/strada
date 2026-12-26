"""E-mail passages made only of header fields, a signature or contact details are not sent to the AI
(9 Dec 2026): on the Petronor mailbox they were a quarter of the passages still analysed, always answered []."""
import json

from packages.documents.services.mail_triage_service import analysable, is_boilerplate


def test_signatures_and_header_blocks_are_boilerplate():
    assert is_boilerplate("Responsable de consolidation\r\nGrupo Petronor Energía, S.A. — Madrid\r\nTel. +33 3 28 26 49 87")
    assert is_boilerplate("Enviado el: 01/01/2020 15:25\nPara: Bertrand Lecomte\nAsunto: Reporting mensual — cierre de enero")
    assert is_boilerplate("Envoyé : mardi 25 août 2020 09:09\r\nÀ : Didier Haquette\r\nObjet : VDU — dérive de l'analyseur")
    assert is_boilerplate("Chargée de recrutement\nPetronor France SAS\nmarie.dupont@petronor.fr\nwww.petronor.fr")
    assert is_boilerplate("   \n----\n")


def test_anything_that_may_carry_a_fact_is_kept():
    assert not is_boilerplate("Budget MDM approuvé par le comex.")
    assert not is_boilerplate("Os recuerdo que el paquete de reporting de enero de 2020 debe cargarse en la herramienta "
                              "de consolidación antes del día 4 hábil.")
    assert not is_boilerplate("Type : presque-accident\nUnité : FCC\nGravité potentielle : élevée")      # a form
    assert not is_boilerplate("- valider le budget\n- nommer un data owner")                             # a list
    assert not is_boilerplate("Ordre;Unité;Priorité\nOT41549;FCC;P3\nOT41238;HCU-1;P2")                  # a table


class _P:
    def __init__(self, doc, content, skipped=False, attachment=False):
        self.document_id, self.content, self.metadata_skipped = doc, content, skipped
        self.email_meta = json.dumps({"is_attachment": attachment})


def test_runs_skip_set_aside_and_boilerplate_parts_of_e_mails_only():
    sig = "Secrétaire générale\nPetronor France SAS\nTél. +33 3 28 29 24 52"
    ps = [_P(1, sig), _P(1, "The steering committee approved the data owner role for asset data."),
          _P(1, "Quoted history of the original message.", skipped=True),
          _P(1, sig, attachment=True),                # an attached file is never treated as a signature
          _P(2, sig)]                                 # document 2 is not an e-mail
    kept = analysable(ps, {1})
    assert [p.content[:9] for p in kept] == ["The steer", "Secrétair", "Secrétair"]
    assert kept[1].document_id == 1 and kept[2].document_id == 2
