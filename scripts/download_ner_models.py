"""Install the named-entity recognition models used by the Data Citizenship discovery.

Run once, on a machine with internet access (models are then used offline):

    python scripts/download_ner_models.py                 # GLiNER multilingual + spaCy for the 7 interface languages
    python scripts/download_ner_models.py --spacy fr en   # only some languages
    python scripts/download_ner_models.py --no-gliner

GLiNER is stored in the Hugging Face cache (HF_HOME); STRADA loads it with local_files_only=True,
so no document text and no request ever leave the machine at run time.
"""
import argparse
import os
import subprocess
import sys

# The seven languages of the STRADA interface, plus the multilingual model used for any other language
SPACY = {"fr": "fr_core_news_md", "en": "en_core_web_md", "nl": "nl_core_news_md", "de": "de_core_news_md",
         "es": "es_core_news_md", "it": "it_core_news_md", "pt": "pt_core_news_md", "xx": "xx_ent_wiki_sm"}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--spacy", nargs="*", default=list(SPACY), help="languages (default: fr en nl de es it pt + xx)")
    ap.add_argument("--no-gliner", action="store_true")
    ap.add_argument("--gliner-model", default=os.environ.get("STRADA_NER_MODEL", "urchade/gliner_multi-v2.1"))
    a = ap.parse_args()
    rc = 0
    if not a.no_gliner:
        try:
            from gliner import GLiNER
            GLiNER.from_pretrained(a.gliner_model)
            print(f"GLiNER model {a.gliner_model}: OK")
        except Exception as exc:
            print(f"GLiNER model {a.gliner_model}: FAILED ({exc})")
            rc = 1
    for lang in a.spacy:
        model = SPACY.get(lang, lang)
        r = subprocess.run([sys.executable, "-m", "spacy", "download", model])
        print(f"spaCy {model}: {'OK' if r.returncode == 0 else 'FAILED'}")
        rc = rc or r.returncode
    return rc


if __name__ == "__main__":
    sys.exit(main())
