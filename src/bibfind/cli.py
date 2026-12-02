"""Command line surface: route a query, verify it, render it."""

from __future__ import annotations

import argparse
import difflib
import json
import re
import sys
import unicodedata
from concurrent.futures import ThreadPoolExecutor

from . import __version__
from . import bibtex, sources
from .sources import NotFound, Record, SourceError

DOI_RE = re.compile(r"10\.\d{4,9}/[^\s\"<>]+")
ARXIV_RE = re.compile(r"(?:arxiv[:\s/]|arxiv\.org/abs/)(\d{4}\.\d{4,5}|[a-z\-]+/\d{7})", re.I)
PMID_RE = re.compile(r"(?:pmid[:\s]|pubmed(?:\.ncbi\.nlm\.nih\.gov)?/)(\d+)", re.I)

USAGE = """\
bibfind {version} - registry-grounded BibTeX

  bibfind "query"                 resolve a title, DOI, arXiv or PMID
  bibfind --json "query"          machine-readable result
  bibfind --no-verify "query"     skip the second-source cross-check
  bibfind --legacy "query"        transliterate for classic BibTeX
  bibfind doctor                  probe each registry from this machine

Never writes a field that no registry supplied. Set BIBFIND_MAILTO to join the
Crossref and OpenAlex polite pools.
""".format(version=__version__)


# --------------------------------------------------------------------------
# verification and gap reporting
# --------------------------------------------------------------------------

def _norm(text: str | None) -> str:
    value = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode().lower()
    value = re.sub(r"[^a-z0-9 ]", " ", value)
    return re.sub(r"\s+", " ", value).strip()


def verify(record: Record) -> tuple[dict, list[str]]:
    if not record.doi:
        return {}, ["no DOI; cross-check skipped"]
    try:
        other = sources.openalex(record.doi)
    except (NotFound, SourceError):
        return {}, ["cross-check unavailable (openalex)"]

    checks: dict[str, bool] = {}
    warnings: list[str] = []

    left, right = _norm(record.title), _norm(other.title)
    if left and right:
        checks["title"] = (
            left == right
            or left in right
            or right in left
            or difflib.SequenceMatcher(None, left, right).ratio() >= 0.9
        )
        if not checks["title"]:
            warnings.append("title differs between providers")

    left_family = _norm(record.authors[0][0]).split()[-1] if record.authors else ""
    right_family = _norm(other.authors[0][0]).split()[-1] if other.authors else ""
    if left_family and right_family:
        checks["authors"] = left_family == right_family
        if not checks["authors"]:
            warnings.append(f"first author differs: {record.authors[0][0]!r} vs openalex {other.authors[0][0]!r}")

    if record.year and other.year:
        checks["year"] = abs(record.year - other.year) <= 1
        if not checks["year"]:
            warnings.append(f"year differs: {record.year} vs openalex {other.year}")

    left_venue, right_venue = _norm(record.container), _norm(other.container)
    if left_venue and right_venue:
        checks["venue"] = left_venue in right_venue or right_venue in left_venue
        if not checks["venue"]:
            warnings.append(f"venue differs: {record.container!r} vs openalex {other.container!r}")

    return checks, warnings


def gaps(record: Record) -> list[str]:
    """Name what the registry did not supply, instead of inventing it."""
    warnings = []
    if record.type == "article":
        for name in ("volume", "pages"):
            if not getattr(record, name):
                warnings.append(f"no {name} in the registry record; field omitted")
    if record.type in ("inproceedings", "incollection") and not record.pages:
        warnings.append("no pages in the registry record; field omitted")
    if not record.doi:
        warnings.append("no DOI; entry is built from title metadata only")
    if not record.year:
        warnings.append("no publication year in the registry record")
    return warnings


# --------------------------------------------------------------------------
# resolution
# --------------------------------------------------------------------------

def _lookup_doi(doi: str) -> Record:
    key = sources.norm_doi(doi).lower()
    if key.startswith(("10.48550/", "10.5281/")):
        chain = (sources.datacite, sources.crossref, sources.doi_org)
    else:
        chain = (sources.crossref, sources.datacite, sources.doi_org)

    errors = []
    for source in chain:
        try:
            return source(doi)
        except NotFound:
            continue
        except SourceError as exc:
            errors.append(f"{source.__name__}: {exc}")
    if errors:
        raise SourceError("; ".join(errors))
    raise NotFound(doi)


def _pick(candidates: list[dict]) -> tuple[dict | None, str]:
    """Decide whether the top hit is safe to resolve without asking."""
    if not candidates:
        return None, "not_found"

    top = candidates[0]
    if top["score"] < 0.5:
        return None, "not_found"
    if top.get("match", 0.0) < 0.9:
        return None, "ambiguous"

    # Same title, different record (preprint vs published): prefer the
    # published version, but keep both visible in the result.
    same_title = [
        hit for hit in candidates
        if _norm(hit["title"]) == _norm(top["title"]) and hit.get("match", 0) >= top.get("match", 0) - 0.01
    ]
    if len(same_title) > 1:
        # Same title can be a preprint, a proceedings version, or an unrelated
        # later deposit reusing the title. Citations are the only cheap signal
        # that separates the paper people mean from the impostor.
        preference = {"article": 3, "inproceedings": 3, "incollection": 3, "book": 2, "misc": 1}
        same_title.sort(
            key=lambda hit: (
                hit.get("citations") or 0,
                preference.get(hit.get("type") or "", 0),
                hit.get("year") or 0,
            ),
            reverse=True,
        )
        top = same_title[0]

    runner_up = next((hit for hit in candidates if _norm(hit["title"]) != _norm(top["title"])), None)
    if runner_up and runner_up.get("match", 0) >= top.get("match", 0) - 0.05:
        return None, "ambiguous"

    return top, "ok"


def _result_status(status: str, query: str, **extra) -> dict:
    result = {"status": status, "query": query, "entry": None, "candidates": [],
              "verified": {}, "warnings": []}
    result.update(extra)
    return result


def resolve(query: str, verify_entry: bool = True, limit: int = 8, mode: str = "biblatex",
            key: str | None = None) -> dict:
    query = (query or "").strip()
    if not query:
        return _result_status("error", query, warnings=["empty query"])

    try:
        pmid = PMID_RE.search(query)
        if pmid:
            doi = sources.pubmed_doi(pmid.group(1))
            if doi:
                return _finish(_lookup_doi(doi), query, verify_entry, mode, key)
            return _result_status("not_found", query,
                                  warnings=[f"PubMed record {pmid.group(1)} carries no DOI"])

        arxiv = ARXIV_RE.search(query)
        if arxiv:
            arxiv_id = re.sub(r"v\d+$", "", arxiv.group(1))
            try:
                record = sources.datacite(f"10.48550/arXiv.{arxiv_id}")
            except (NotFound, SourceError):
                record = sources.arxiv_abs(arxiv_id)
            return _finish(record, query, verify_entry, mode, key)

        doi = DOI_RE.search(query)
        if doi:
            return _finish(_lookup_doi(doi.group(0)), query, verify_entry, mode, key)
    except NotFound:
        return _result_status("not_found", query, warnings=["no registry record for that identifier"])
    except SourceError as exc:
        return _result_status("error", query, warnings=[str(exc)])

    try:
        candidates = sources.search(query, max(limit, 20))
    except SourceError as exc:
        return _result_status("error", query, warnings=[str(exc)])
    chosen, status = _pick(candidates[:limit])

    if status != "ok" or chosen is None:
        if status == "not_found":
            return _result_status(
                "not_found", query,
                candidates=candidates[:3],
                warnings=["no confident match in any registry; nearest results are shown for reference only"],
            )
        return _result_status(status, query, candidates=candidates[:limit])

    try:
        record = _lookup_doi(chosen["doi"])
    except (NotFound, SourceError) as exc:
        return _result_status("error", query, warnings=[f"matched {chosen['doi']} but lookup failed: {exc}"])

    chosen_doi = sources.norm_doi(chosen["doi"]).lower()
    siblings = [
        hit for hit in candidates
        if _norm(hit["title"]) == _norm(chosen["title"]) and hit["doi"].lower() != chosen_doi
    ]
    return _finish(record, query, verify_entry, mode, key, siblings)


def _finish(record: Record, query: str, verify_entry: bool, mode: str, key: str | None,
            siblings: list[dict] | None = None) -> dict:
    checks, verify_warnings = verify(record) if verify_entry else ({}, [])
    warnings = gaps(record) + record.warnings + verify_warnings
    for hit in siblings or []:
        warnings.append(
            f"same title also registered as {hit['doi']} ({hit.get('type') or 'unknown type'}, {hit.get('year')})"
        )

    notes = [f"bibfind {__version__} | {record.source.get('provider')} {record.source.get('id')} "
             f"| fetched {record.source.get('fetched_at')}"]
    if checks:
        passed = [name for name, ok in checks.items() if ok]
        failed = [name for name, ok in checks.items() if not ok]
        if passed:
            notes.append("cross-checked: " + ", ".join(passed))
        if failed:
            notes.append("NOT confirmed: " + ", ".join(failed))
    for warning in warnings:
        notes.append(warning)

    rendered = bibtex.render(record, key=key, mode=mode, notes=notes)

    return _result_status(
        "ok", query,
        entry={
            "key": key or bibtex.make_key(record),
            "type": record.type,
            "doi": record.doi,
            "bibtex": rendered,
        },
        verified=checks,
        warnings=warnings,
        source=record.source,
    )


# --------------------------------------------------------------------------
# doctor
# --------------------------------------------------------------------------

_PROBES = [
    ("crossref", lambda: sources.crossref("10.1145/3292500.3330701")),
    ("openalex", lambda: sources.openalex("10.1145/3292500.3330701")),
    ("datacite", lambda: sources.datacite("10.48550/arXiv.1706.03762")),
    ("doi.org", lambda: sources.doi_org("10.1145/3292500.3330701")),
    ("pubmed", lambda: sources.pubmed_search("attention is all you need", 1)),
    ("arxiv-abs", lambda: sources.arxiv_abs("1706.03762")),
]


def _probe(name: str, fn) -> tuple[str, str, int, str]:
    import time

    started = time.monotonic()
    try:
        value = fn()
        elapsed = int((time.monotonic() - started) * 1000)
        if isinstance(value, Record):
            detail = value.title[:58]
        elif isinstance(value, list):
            detail = f"{len(value)} hit(s)"
        else:
            detail = str(value)[:58]
        return name, "ok", elapsed, detail
    except (NotFound, SourceError, ValueError) as exc:
        elapsed = int((time.monotonic() - started) * 1000)
        return name, "FAIL", elapsed, str(exc)[:58]


def doctor_text() -> str:
    with ThreadPoolExecutor(max_workers=len(_PROBES)) as pool:
        rows = list(pool.map(lambda probe: _probe(*probe), _PROBES))

    mailto = sources.MAILTO or "unset (set BIBFIND_MAILTO for the polite pools)"
    lines = [f"bibfind {__version__} | mailto: {mailto}", ""]
    for name, state, elapsed, detail in rows:
        lines.append(f"  {name:<10} {state:<4} {elapsed:>5} ms  {detail}")
    return "\n".join(lines)


# --------------------------------------------------------------------------
# output
# --------------------------------------------------------------------------

def _human(result: dict) -> str:
    status = result["status"]
    if status == "ok":
        return result["entry"]["bibtex"]
    if status == "ambiguous":
        lines = [f"Ambiguous: {len(result['candidates'])} candidates for {result['query']!r}.", ""]
        for index, hit in enumerate(result["candidates"], 1):
            venue = f" - {hit['venue']}" if hit.get("venue") else ""
            cites = f" · {hit['citations']} cites" if hit.get("citations") else ""
            lines.append(f"  {index}. [{hit['score']:.2f}] {hit['title']} ({hit.get('year') or 'n.d.'}){venue}{cites}")
            lines.append(f"     {hit['doi']}")
        lines += ["", "Resolve one with its DOI, or use a more specific title."]
        return "\n".join(lines)
    if status == "not_found":
        lines = [f"No registry record found for {result['query']!r}.", "No BibTeX was generated."]
        lines += [f"  {warning}" for warning in result["warnings"]]
        if result["candidates"]:
            lines += ["", "Nearest results (not a match):"]
            for hit in result["candidates"]:
                lines.append(f"  - [{hit['score']:.2f}] {hit['title']} ({hit.get('year') or 'n.d.'}) {hit['doi']}")
        return "\n".join(lines)
    return "\n".join([f"Error: {warning}" for warning in result["warnings"]] or ["Error"])


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)

    if argv and argv[0] in ("doctor", "--doctor"):
        print(doctor_text())
        return 0
    if not argv or argv[0] in ("-h", "--help"):
        print(USAGE)
        return 0

    parser = argparse.ArgumentParser(prog="bibfind", add_help=False)
    parser.add_argument("query", nargs="+")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--no-verify", action="store_true")
    parser.add_argument("--legacy", action="store_true")
    parser.add_argument("--limit", type=int, default=8)
    parser.add_argument("--key")
    args = parser.parse_args(argv)

    result = resolve(
        " ".join(args.query),
        verify_entry=not args.no_verify,
        limit=args.limit,
        mode="legacy" if args.legacy else "biblatex",
        key=args.key,
    )

    if args.json:
        print(json.dumps(result, indent=2, ensure_ascii=False))
    else:
        print(_human(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
