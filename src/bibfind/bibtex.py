"""Render a Record as BibTeX.

The renderer is the only place that knows about BibTeX syntax. It never fills
in a field the record does not have: a missing value is omitted, not guessed.
"""

from __future__ import annotations

import re
import unicodedata

from .sources import Record, normalize_pages

_FIELD_ORDER = {
    "article": ["author", "title", "journal", "year", "volume", "number", "pages", "publisher", "doi", "url"],
    "inproceedings": ["author", "title", "booktitle", "year", "pages", "publisher", "doi", "url"],
    "incollection": ["author", "title", "booktitle", "year", "pages", "publisher", "doi", "url"],
    "book": ["author", "title", "publisher", "year", "volume", "doi", "url"],
    "misc": ["author", "title", "year", "howpublished", "publisher", "eprint", "archivePrefix", "primaryClass", "doi", "url"],
    "techreport": ["author", "title", "institution", "year", "number", "doi", "url"],
    "phdthesis": ["author", "title", "school", "year", "doi", "url"],
    "mastersthesis": ["author", "title", "school", "year", "doi", "url"],
}

_SPECIAL = {"&": r"\&", "%": r"\%", "$": r"\$", "#": r"\#", "_": r"\_"}
_LEGACY = {"ß": r"{\ss}", "ø": r"{\o}", "Ø": r"{\O}", "æ": r"{\ae}", "Æ": r"{\AE}",
           "œ": r"{\oe}", "Œ": r"{\OE}", "ł": r"{\l}", "Ł": r"{\L}", "đ": r"{\dj}",
           "þ": r"{\th}", "Þ": r"{\TH}", "ı": r"{\i}",
           "\u2019": "'", "\u2018": "`", "\u201c": '"', "\u201d": '"',
           "\u2013": "--", "\u2014": "---", "\u2026": r"\ldots{}"}


def _ascii(text: str) -> str:
    for char, replacement in _LEGACY.items():
        text = text.replace(char, replacement)
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def escape(text: str | None, legacy: bool = False) -> str:
    value = text or ""
    if legacy:
        value = _ascii(value)
    for char, replacement in _SPECIAL.items():
        value = value.replace(char, replacement)
    return value


def make_key(record: Record) -> str:
    family = ""
    if record.authors:
        family = _ascii(record.authors[0][0])
    family = re.sub(r"[^A-Za-z]", "", family).capitalize() or "Anon"
    year = str(record.year) if record.year else "nd"

    word = "paper"
    for token in re.findall(r"[A-Za-z][A-Za-z\-]+", _ascii(record.title or "")):
        if len(token) >= 3 and token.lower() not in {"the", "and", "for", "with", "from", "this", "that", "all", "are", "its"}:
            word = token.capitalize()
            break
    return f"{family}{year}{word}"


def _author_string(record: Record, legacy: bool) -> str:
    parts = []
    for family, given in record.authors:
        if family.startswith("{") and family.endswith("}"):
            parts.append(family)  # organisation, already protected
        elif given:
            parts.append(f"{escape(family, legacy)}, {escape(given, legacy)}")
        else:
            parts.append(escape(family, legacy))
    return " and ".join(parts)


def _values(record: Record, legacy: bool) -> dict[str, str]:
    values = {
        "author": _author_string(record, legacy),
        "title": "{" + escape(re.sub(r"\.$", "", record.title or ""), legacy) + "}",
        "year": str(record.year) if record.year else "",
        "doi": escape(record.doi, legacy),
        "url": escape(record.url, legacy),
        "pages": escape(normalize_pages(record.pages), legacy),
        "volume": escape(record.volume, legacy),
        "number": escape(record.issue, legacy),
        "publisher": escape(record.publisher, legacy),
        "eprint": escape(record.eprint, legacy),
        "archivePrefix": escape(record.eprint_archive, legacy),
        "primaryClass": escape(record.eprint_class, legacy),
    }

    if record.type == "article":
        values["journal"] = escape(record.container, legacy)
    if record.type in ("inproceedings", "incollection"):
        values["booktitle"] = escape(record.container, legacy)
    if record.type in ("techreport", "phdthesis", "mastersthesis"):
        values["institution"] = escape(record.publisher, legacy)
        values["school"] = escape(record.publisher, legacy)

    # A preprint has no publisher worth citing; the eprint fields carry it.
    if record.type == "misc" and record.eprint:
        values["publisher"] = ""

    return {name: value for name, value in values.items() if value}


def render(record: Record, key: str | None = None, mode: str = "biblatex", notes: list[str] | None = None) -> str:
    legacy = mode == "legacy"
    entry_key = key or make_key(record)
    entry_type = record.type if record.type in _FIELD_ORDER else "misc"
    values = _values(record, legacy)

    names = [name for name in _FIELD_ORDER[entry_type] if values.get(name)]
    width = max((len(name) for name in names), default=0)

    lines = [f"@{entry_type}{{{entry_key},"]
    for index, name in enumerate(names):
        suffix = "," if index < len(names) - 1 else ""
        lines.append(f"  {name.ljust(width)} = {{{values[name]}}}{suffix}")
    lines.append("}")

    for note in notes or []:
        lines.append(f"% {note}")

    return "\n".join(lines)
