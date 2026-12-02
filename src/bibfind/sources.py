"""Fetch and normalize bibliographic metadata from public registries.

Every source function returns the same Record shape, so the renderer never
needs to know where the data came from. That shared return type is the only
"normalization layer" this tool has.
"""

from __future__ import annotations

import html
import json
import os
import re
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone

from . import __version__

MAILTO = os.environ.get("BIBFIND_MAILTO", "").strip()
TIMEOUT = 20


class NotFound(Exception):
    """The registry has no record for this identifier."""


class SourceError(Exception):
    """The registry was unreachable or returned something unusable."""


@dataclass
class Record:
    type: str
    title: str
    authors: list[tuple[str, str]] = field(default_factory=list)
    year: int | None = None
    container: str | None = None
    volume: str | None = None
    issue: str | None = None
    pages: str | None = None
    publisher: str | None = None
    doi: str | None = None
    url: str | None = None
    eprint: str | None = None
    eprint_archive: str | None = None
    eprint_class: str | None = None
    source: dict = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)


# --------------------------------------------------------------------------
# transport: one function, no layer
# --------------------------------------------------------------------------

def _user_agent() -> str:
    ua = f"bibfind/{__version__} (+https://example.invalid/bibfind)"
    if MAILTO:
        ua += f" mailto:{MAILTO}"
    return ua


def _fetch(url: str, accept: str = "application/json") -> bytes:
    headers = {"User-Agent": _user_agent(), "Accept": accept}
    last: Exception | None = None
    for attempt in range(2):
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
                return resp.read()
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                raise NotFound(url) from None
            last = exc
            if exc.code != 429 and exc.code < 500:
                break
        except (urllib.error.URLError, TimeoutError) as exc:
            last = exc
        if attempt == 0:
            time.sleep(1.0)
    raise SourceError(f"{url}: {last}")


def _get_json(url: str, accept: str = "application/json") -> dict:
    return json.loads(_fetch(url, accept).decode("utf-8"))


def _get_text(url: str) -> str:
    browser_ua = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 bibfind"
    req = urllib.request.Request(url, headers={"User-Agent": browser_ua})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            return resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise NotFound(url) from None
        raise SourceError(f"{url}: {exc}") from None
    except (urllib.error.URLError, TimeoutError) as exc:
        raise SourceError(f"{url}: {exc}") from None


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# --------------------------------------------------------------------------
# small normalizers
# --------------------------------------------------------------------------

def clean(value) -> str:
    if value is None:
        return ""
    return re.sub(r"\s+", " ", html.unescape(str(value))).strip()


def _first(value):
    if isinstance(value, list):
        return value[0] if value else None
    return value


def _year(parts) -> int | None:
    try:
        return int(parts[0][0])
    except (TypeError, IndexError, ValueError):
        return None


def _split_name(name: str) -> tuple[str, str]:
    """'Vaswani, Ashish' | 'Takuya Akiba' | 'Sykes B' | ', Gabriel' -> (family, given)."""
    name = clean(name)
    if not name:
        return "", ""
    if "," in name:
        family, given = (part.strip() for part in name.split(",", 1))
        if not family:
            return given, ""
        return family, given
    parts = name.split()
    if len(parts) == 1:
        return parts[0], ""
    if len(parts[-1]) <= 3 and parts[-1].isupper():
        # PubMed style: "Sykes B" -> surname first, initials last
        return " ".join(parts[:-1]), parts[-1]
    return parts[-1], " ".join(parts[:-1])


def normalize_pages(value) -> str | None:
    text = clean(value)
    if not text:
        return None
    text = text.replace("\u2013", "-").replace("\u2014", "-")
    text = re.sub(r"\s*-+\s*", "--", text)
    return text


def norm_doi(value: str) -> str:
    doi = clean(value)
    doi = re.sub(r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)", "", doi, flags=re.I)
    return doi.strip().rstrip(".,;)")


# --------------------------------------------------------------------------
# Crossref
# --------------------------------------------------------------------------

_CROSSREF_TYPES = {
    "journal-article": "article",
    "proceedings-article": "inproceedings",
    "book": "book",
    "monograph": "book",
    "book-chapter": "incollection",
    "book-section": "incollection",
    "reference-entry": "incollection",
    "posted-content": "misc",
    "report": "techreport",
    "dissertation": "phdthesis",
    "dataset": "misc",
    "peer-review": "misc",
    "component": "misc",
    "other": "misc",
}


def crossref(doi: str) -> Record:
    url = "https://api.crossref.org/works/" + urllib.parse.quote(norm_doi(doi), safe="/:;()<>")
    msg = _get_json(url)["message"]

    title = clean(_first(msg.get("title")))
    subtitle = clean(_first(msg.get("subtitle")))
    if subtitle and subtitle.lower() not in title.lower():
        title = f"{title}: {subtitle}" if title else subtitle
    title = re.sub(r"\.$", "", title)

    authors: list[tuple[str, str]] = []
    for author in msg.get("author") or []:
        family = clean(author.get("family"))
        given = clean(author.get("given"))
        if family:
            authors.append((family, given))
        elif author.get("name"):
            authors.append(("{" + clean(author["name"]) + "}", ""))

    year = None
    for key in ("issued", "published-print", "published-online", "created"):
        year = _year((msg.get(key) or {}).get("date-parts"))
        if year:
            break

    return Record(
        type=_CROSSREF_TYPES.get(msg.get("type"), "misc"),
        title=title,
        authors=authors,
        year=year,
        container=clean(_first(msg.get("container-title"))) or None,
        volume=clean(msg.get("volume")) or None,
        issue=clean(msg.get("issue")) or None,
        pages=normalize_pages(msg.get("page")),
        publisher=clean(msg.get("publisher")) or None,
        doi=norm_doi(msg.get("DOI") or doi),
        url=clean(msg.get("URL")) or None,
        source={"provider": "crossref", "id": norm_doi(msg.get("DOI") or doi), "url": url, "fetched_at": _now()},
    )


# --------------------------------------------------------------------------
# OpenAlex
# --------------------------------------------------------------------------

_OPENALEX_TYPES = {
    "article": "article",
    "review": "article",
    "book": "book",
    "book-chapter": "incollection",
    "dissertation": "phdthesis",
    "report": "techreport",
    "preprint": "misc",
    "dataset": "misc",
    "standard": "misc",
}


def openalex(doi: str) -> Record:
    key = norm_doi(doi).lower()
    url = "https://api.openalex.org/works/doi:" + urllib.parse.quote(key, safe="/:;()<>-_.")
    msg = _get_json(url)

    authors = []
    for authorship in msg.get("authorships") or []:
        name = clean((authorship.get("author") or {}).get("display_name"))
        if name:
            authors.append(_split_name(name))

    biblio = msg.get("biblio") or {}
    first, last = clean(biblio.get("first_page")), clean(biblio.get("last_page"))
    pages = normalize_pages(f"{first}-{last}" if first and last else first)

    venue = clean(((msg.get("primary_location") or {}).get("source") or {}).get("display_name"))

    return Record(
        type=_OPENALEX_TYPES.get(msg.get("type"), "misc"),
        title=clean(msg.get("title")),
        authors=authors,
        year=msg.get("publication_year"),
        container=venue or None,
        pages=pages,
        doi=norm_doi(msg.get("doi") or doi),
        source={"provider": "openalex", "id": key, "url": url, "fetched_at": _now()},
    )


# --------------------------------------------------------------------------
# DataCite (includes arXiv via 10.48550)
# --------------------------------------------------------------------------

_DATACITE_TYPES = {
    "Preprint": "misc",
    "Dataset": "misc",
    "Software": "misc",
    "Text": "article",
    "JournalArticle": "article",
    "ConferencePaper": "inproceedings",
    "Book": "book",
    "BookChapter": "incollection",
    "Dissertation": "phdthesis",
    "Report": "techreport",
}


def datacite(doi: str) -> Record:
    key = norm_doi(doi)
    url = "https://api.datacite.org/dois/" + urllib.parse.quote(key, safe="/:;()<>")
    attrs = _get_json(url)["data"]["attributes"]

    title = clean(_first([t.get("title") for t in attrs.get("titles") or []]) or "")
    authors: list[tuple[str, str]] = []
    for creator in attrs.get("creators") or []:
        if creator.get("name"):
            family, given = _split_name(creator["name"])
        elif creator.get("familyName"):
            family, given = clean(creator.get("familyName")), clean(creator.get("givenName"))
        else:
            continue
        if family or given:
            authors.append((family, given))

    types = attrs.get("types") or {}
    record_type = _DATACITE_TYPES.get(clean(types.get("resourceTypeGeneral")), "misc")

    arxiv_id = None
    match = re.search(r"arxiv\.(.+)$", key, re.I)
    if match:
        arxiv_id = match.group(1)
    elif (attrs.get("url") or "").startswith("https://arxiv.org/abs/"):
        arxiv_id = clean(attrs["url"]).rsplit("/", 1)[-1]

    eprint_class = None
    for subject in attrs.get("subjects") or []:
        found = re.search(r"\(([a-z\-]+(?:\.[A-Z]{2})?)\)", clean(subject.get("subject")))
        if found:
            eprint_class = found.group(1)
            break

    container = None
    if attrs.get("container") and attrs["container"].get("title"):
        container = clean(attrs["container"]["title"])

    record = Record(
        type="misc" if arxiv_id else record_type,
        title=title,
        authors=authors,
        year=attrs.get("publicationYear"),
        container=container,
        publisher=clean(attrs.get("publisher")) or None,
        doi=f"10.48550/arXiv.{arxiv_id}" if arxiv_id else key,
        url=clean(attrs.get("url")) or None,
        eprint=arxiv_id,
        eprint_archive="arXiv" if arxiv_id else None,
        eprint_class=eprint_class,
        source={"provider": "datacite", "id": key, "url": url, "fetched_at": _now()},
    )
    version = clean(attrs.get("version"))
    if arxiv_id and version.isdigit() and int(version) > 1 and record.year:
        record.warnings.append(
            f"arXiv revision v{version} exists; {record.year} is the original submission date"
        )
    return record


# --------------------------------------------------------------------------
# CSL-JSON via doi.org: universal fallback for any registration agency
# --------------------------------------------------------------------------

_CSL_TYPES = {
    "article-journal": "article",
    "paper-conference": "inproceedings",
    "chapter": "incollection",
    "book": "book",
    "dataset": "misc",
    "software": "misc",
    "thesis": "phdthesis",
    "report": "techreport",
    "manuscript": "misc",
    "posted-content": "misc",
    "article": "article",
}


def doi_org(doi: str) -> Record:
    key = norm_doi(doi)
    url = "https://doi.org/" + urllib.parse.quote(key, safe="/:;()<>")
    msg = _get_json(url, accept="application/vnd.citationstyles.csl+json")

    authors: list[tuple[str, str]] = []
    for author in msg.get("author") or []:
        if author.get("literal"):
            authors.append(("{" + clean(author["literal"]) + "}", ""))
        elif author.get("family"):
            authors.append((clean(author.get("family")), clean(author.get("given"))))

    year = _year((msg.get("issued") or {}).get("date-parts"))

    return Record(
        type=_CSL_TYPES.get(msg.get("type"), "misc"),
        title=clean(msg.get("title")),
        authors=authors,
        year=year,
        container=clean(msg.get("container-title")) or None,
        volume=clean(msg.get("volume")) or None,
        issue=clean(msg.get("issue")) or None,
        pages=normalize_pages(msg.get("page")),
        publisher=clean(msg.get("publisher")) or None,
        doi=norm_doi(msg.get("DOI") or key),
        url=clean(msg.get("URL")) or None,
        source={"provider": "doi.org", "id": key, "url": url, "fetched_at": _now()},
    )


# --------------------------------------------------------------------------
# arXiv HTML fallback (only when DataCite has no record)
# --------------------------------------------------------------------------

def arxiv_abs(arxiv_id: str) -> Record:
    arxiv_id = re.sub(r"v\d+$", "", arxiv_id.strip())
    url = f"https://arxiv.org/abs/{arxiv_id}"
    page = _get_text(url)

    def meta(name: str) -> str | None:
        found = re.search(rf'<meta name="{name}" content="([^"]*)"', page)
        return html.unescape(found.group(1)) if found else None

    title = clean(meta("citation_title"))
    if not title:
        raise NotFound(url)

    authors = [_split_name(a) for a in re.findall(r'<meta name="citation_author" content="([^"]*)"', page)]
    date = meta("citation_date") or meta("citation_online_date") or ""
    year = int(date[:4]) if date[:4].isdigit() else None

    record = Record(
        type="misc",
        title=title,
        authors=authors,
        year=year,
        doi=f"10.48550/arXiv.{arxiv_id}",
        url=url,
        eprint=arxiv_id,
        eprint_archive="arXiv",
        source={"provider": "arxiv-abs", "id": arxiv_id, "url": url, "fetched_at": _now()},
    )
    online = meta("citation_online_date") or ""
    if online and year and online[:4].isdigit() and int(online[:4]) != year:
        record.warnings.append(f"revision dated {online[:10]}; citation year is the v1 date {year}")
    return record


# --------------------------------------------------------------------------
# PubMed: a pointer to a DOI for biomedical articles
# --------------------------------------------------------------------------

def pubmed_doi(pmid: str) -> str | None:
    url = f"https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esummary.fcgi?db=pubmed&id={pmid}&retmode=json"
    item = (_get_json(url).get("result") or {}).get(str(pmid))
    if not item:
        raise NotFound(url)
    for article_id in item.get("articleids") or []:
        if article_id.get("idtype") == "doi":
            return norm_doi(article_id.get("value"))
    return None


def pubmed_search(term: str, limit: int = 5) -> list[str]:
    query = urllib.parse.urlencode({"db": "pubmed", "term": term, "retmode": "json", "retmax": limit})
    data = _get_json("https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi?" + query)
    return (data.get("esearchresult") or {}).get("idlist") or []


# --------------------------------------------------------------------------
# search
# --------------------------------------------------------------------------

_STOPWORDS = {
    "a", "an", "the", "of", "and", "for", "in", "on", "to", "with", "is", "are",
    "at", "by", "from", "as", "its", "this", "that", "we", "you", "all",
}


def _tokens(text: str) -> list[str]:
    ascii_text = unicodedata.normalize("NFKD", clean(text)).encode("ascii", "ignore").decode()
    ascii_text = re.sub(r"[^a-z0-9 ]", " ", ascii_text.lower())
    return [word for word in ascii_text.split() if word and word not in _STOPWORDS]


def title_score(query: str, title: str, venue: str = "", year: int | None = None) -> float:
    """Share of the query's terms found in title, venue or year.

    Recall, not precision: people search with author and venue keywords too
    ("optuna kdd 2019"), and those legitimately do not appear in the title.
    """
    query_terms = set(_tokens(query))
    if not query_terms:
        return 0.0
    haystack = set(_tokens(title)) | set(_tokens(venue))
    if year:
        haystack.add(str(year))
    if not haystack:
        return 0.0
    return len(query_terms & haystack) / len(query_terms)


def title_exactness(query: str, title: str) -> float:
    """F1 of query terms against title terms. Near 1.0 only for a pasted title."""
    query_terms = set(_tokens(query))
    title_terms = set(_tokens(title))
    if not query_terms or not title_terms:
        return 0.0
    overlap = len(query_terms & title_terms)
    if not overlap:
        return 0.0
    recall = overlap / len(query_terms)
    precision = overlap / len(title_terms)
    return 2 * precision * recall / (precision + recall)


def _search_openalex(query: str, limit: int) -> list[dict]:
    params = {
        "search": query,
        "per-page": limit,
        "select": "id,doi,title,publication_year,type,primary_location,cited_by_count",
    }
    if MAILTO:
        params["mailto"] = MAILTO
    data = _get_json("https://api.openalex.org/works?" + urllib.parse.urlencode(params))
    hits = []
    for work in data.get("results") or []:
        doi = norm_doi(work.get("doi") or "")
        if not doi:
            continue
        venue = clean(((work.get("primary_location") or {}).get("source") or {}).get("display_name"))
        hits.append({
            "doi": doi,
            "title": clean(work.get("title")),
            "year": work.get("publication_year"),
            "venue": venue,
            "type": work.get("type"),
            "citations": work.get("cited_by_count") or 0,
        })
    return hits


def _search_crossref(query: str, limit: int) -> list[dict]:
    params = {
        "query.bibliographic": query,
        "rows": limit,
        "select": "DOI,title,subtitle,issued,container-title,type",
    }
    if MAILTO:
        params["mailto"] = MAILTO
    data = _get_json("https://api.crossref.org/works?" + urllib.parse.urlencode(params))
    hits = []
    for item in (data.get("message") or {}).get("items") or []:
        if item.get("type") in ("component", "peer-review", "paratext", "grant"):
            continue
        doi = norm_doi(item.get("DOI") or "")
        if not doi:
            continue
        title = clean(_first(item.get("title")))
        subtitle = clean(_first(item.get("subtitle")))
        if subtitle and subtitle.lower() not in title.lower():
            title = f"{title}: {subtitle}" if title else subtitle
        hits.append({
            "doi": doi,
            "title": re.sub(r"\.$", "", title),
            "year": _year((item.get("issued") or {}).get("date-parts")),
            "venue": clean(_first(item.get("container-title"))),
            "type": item.get("type"),
            "citations": 0,
        })
    return hits


def search(query: str, limit: int = 8) -> list[dict]:
    pool = max(20, limit * 2)
    hits: list[dict] = []
    reachable = 0
    for source in (_search_openalex, _search_crossref):
        try:
            hits.extend(source(query, pool))
            reachable += 1
        except (NotFound, SourceError):
            continue
    if not reachable:
        raise SourceError("no search source reachable")

    best: dict[str, dict] = {}
    for hit in hits:
        key = hit["doi"].lower()
        hit["score"] = round(title_score(query, hit["title"], hit.get("venue") or "", hit.get("year")), 3)
        hit["match"] = round(title_exactness(query, hit["title"]), 3)
        current = best.get(key)
        if current is None or (hit["score"], hit.get("citations") or 0) > (current["score"], current.get("citations") or 0):
            best[key] = hit

    ranked = sorted(
        best.values(),
        key=lambda h: (-h["score"], -(h.get("citations") or 0), -(h.get("year") or 0)),
    )
    return ranked[:limit]
