"""Controlled vocabularies for rights and genre/form."""
from __future__ import annotations

# rightsstatements.org (all 12) + Creative Commons
RIGHTS = {
    "http://rightsstatements.org/vocab/InC/1.0/": "In Copyright",
    "http://rightsstatements.org/vocab/InC-OW-EU/1.0/": "In Copyright – EU Orphan Work",
    "http://rightsstatements.org/vocab/InC-EDU/1.0/": "In Copyright – Educational Use Permitted",
    "http://rightsstatements.org/vocab/InC-NC/1.0/": "In Copyright – Non-Commercial Use Permitted",
    "http://rightsstatements.org/vocab/InC-RUU/1.0/": "In Copyright – Rights-holder(s) Unlocatable or Unidentifiable",
    "http://rightsstatements.org/vocab/NoC-CR/1.0/": "No Copyright – Contractual Restrictions",
    "http://rightsstatements.org/vocab/NoC-NC/1.0/": "No Copyright – Non-Commercial Use Only",
    "http://rightsstatements.org/vocab/NoC-OKLR/1.0/": "No Copyright – Other Known Legal Restrictions",
    "http://rightsstatements.org/vocab/NoC-US/1.0/": "No Copyright – United States",
    "http://rightsstatements.org/vocab/CNE/1.0/": "Copyright Not Evaluated",
    "http://rightsstatements.org/vocab/UND/1.0/": "Copyright Undetermined",
    "http://rightsstatements.org/vocab/NKC/1.0/": "No Known Copyright",
    "https://creativecommons.org/publicdomain/mark/1.0/": "Public Domain Mark 1.0",
    "https://creativecommons.org/publicdomain/zero/1.0/": "CC0 1.0",
    "https://creativecommons.org/licenses/by/4.0/": "CC BY 4.0",
    "https://creativecommons.org/licenses/by-sa/4.0/": "CC BY-SA 4.0",
    "https://creativecommons.org/licenses/by-nc/4.0/": "CC BY-NC 4.0",
    "https://creativecommons.org/licenses/by-nc-nd/4.0/": "CC BY-NC-ND 4.0",
}

# Library of Congress Genre/Form Terms (LCGFT) commonly needed for digitised collections
LCGFT = ["Archival materials", "Administrative regulations", "Annual reports", "Atlases", "Biographies",
         "Cadastral maps", "Census data", "Constitutions", "Correspondence", "Court decisions and opinions",
         "Diaries", "Dictionaries", "Engineering drawings", "Gazetteers", "Government publications",
         "Handbooks and manuals", "Historical maps", "Laws", "Legislative materials", "Manuscripts",
         "Maps", "Minutes (Records)", "Newspapers", "Palm-leaf manuscripts", "Periodicals", "Photographs",
         "Plans (Drawings)", "Portrait photographs", "Posters", "Reports", "Road maps", "Statistics",
         "Telephone directories", "Textbooks", "Topographic maps", "Treaties"]
DEFAULT_GENRE = {"map": ["Maps"], "photo": ["Photographs"], "document": ["Archival materials"]}


def rights_label(uri: str | None) -> str | None:
    return RIGHTS.get(uri or "")
