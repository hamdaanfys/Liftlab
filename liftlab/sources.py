"""Clients for free scholarly search APIs. Each returns a list of `Paper`."""

import re
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field

import httpx

from liftlab import config

USER_AGENT = f"LiftLab/0.1 (mailto:{config.CONTACT_EMAIL})" if config.CONTACT_EMAIL else "LiftLab/0.1"
_http = httpx.Client(timeout=30, headers={"User-Agent": USER_AGENT}, follow_redirects=True)


@dataclass
class Paper:
    title: str
    source: str
    doi: str | None = None
    pmid: str | None = None
    openalex_id: str | None = None
    year: int | None = None
    abstract: str | None = None
    journal: str | None = None
    authors: list[str] = field(default_factory=list)
    url: str | None = None
    cited_by_count: int | None = None


def normalize_doi(doi: str | None) -> str | None:
    if not doi:
        return None
    doi = re.sub(r"^(https?://(dx\.)?doi\.org/|doi:)", "", doi.strip(), flags=re.I)
    return doi.lower() or None


def _redact(text: str) -> str:
    return re.sub(r"(api_key=)[^&'\"\s]+", r"\1***", text)


def _raise_for_status(resp: httpx.Response) -> None:
    # httpx puts the full URL in the message; keep the API key out of logs and saved results.
    try:
        resp.raise_for_status()
    except httpx.HTTPStatusError as e:
        raise httpx.HTTPStatusError(_redact(str(e)), request=e.request, response=e.response) from None


def _get(url: str, params: dict, retries: int = 3) -> httpx.Response:
    for attempt in range(retries):
        resp = _http.get(url, params=params)
        if resp.status_code == 429 or resp.status_code >= 500:
            time.sleep(2**attempt)
            continue
        _raise_for_status(resp)
        return resp
    _raise_for_status(resp)
    return resp


# ── OpenAlex ────────────────────────────────────────────────────────────────

def _abstract_from_inverted_index(index: dict | None) -> str | None:
    if not index:
        return None
    words = sorted((pos, word) for word, positions in index.items() for pos in positions)
    return " ".join(word for _, word in words)


OPENALEX_SELECT = ("id,doi,display_name,publication_year,abstract_inverted_index,"
                   "primary_location,authorships,ids,type,cited_by_count")


def _openalex_params(**params) -> dict:
    if config.CONTACT_EMAIL:
        params["mailto"] = config.CONTACT_EMAIL
    if config.OPENALEX_API_KEY:
        params["api_key"] = config.OPENALEX_API_KEY
    return params


def _parse_openalex_work(w: dict) -> Paper | None:
    if not w.get("display_name"):
        return None
    pmid = (w.get("ids") or {}).get("pmid")
    source = ((w.get("primary_location") or {}).get("source") or {})
    return Paper(
        title=w["display_name"],
        source="openalex",
        doi=normalize_doi(w.get("doi")),
        pmid=pmid.rstrip("/").rsplit("/", 1)[-1] if pmid else None,
        openalex_id=w["id"].rsplit("/", 1)[-1],
        year=w.get("publication_year"),
        abstract=_abstract_from_inverted_index(w.get("abstract_inverted_index")),
        journal=source.get("display_name"),
        authors=[a["author"]["display_name"] for a in w.get("authorships") or [] if a.get("author")],
        url=w.get("doi") or w["id"],
        cited_by_count=w.get("cited_by_count"),
    )


def openalex_works(filter: str, search: str | None = None, limit: int = 200) -> list[Paper]:
    """Works matching an OpenAlex filter (articles and reviews only), following cursors up to `limit`.

    Cursor paging past the first page needs LIFTLAB_OPENALEX_API_KEY.
    """
    papers: list[Paper] = []
    per_page = min(200, limit)
    cursor = "*"
    while cursor and len(papers) < limit:
        params = _openalex_params(filter=f"{filter},type:article|review", select=OPENALEX_SELECT,
                                  cursor=cursor, **{"per-page": per_page})
        if search:
            params["search"] = search
        data = _get("https://api.openalex.org/works", params).json()
        papers += [p for w in data["results"] if (p := _parse_openalex_work(w))]
        cursor = data["meta"].get("next_cursor") if data["results"] else None
    return papers[:limit]


def search_openalex(query: str, limit: int = 10) -> list[Paper]:
    # No has_abstract filter: missing abstracts are backfilled from PubMed after dedupe.
    params = _openalex_params(search=query, filter="type:article|review", select=OPENALEX_SELECT,
                              **{"per-page": limit})
    results = _get("https://api.openalex.org/works", params).json()["results"]
    return [p for w in results if (p := _parse_openalex_work(w))]


def openalex_references(work_id: str, limit: int = 300) -> list[Paper]:
    """Papers that `work_id` cites."""
    return openalex_works(f"cited_by:{work_id}", limit=limit)


def openalex_citing(work_id: str, search: str | None = None, limit: int = 50) -> list[Paper]:
    """Papers that cite `work_id`, optionally narrowed by a search, most relevant first."""
    return openalex_works(f"cites:{work_id}", search=search, limit=limit)


# ── PubMed (NCBI E-utilities) ───────────────────────────────────────────────

EUTILS = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"
_last_ncbi_call = 0.0


def _ncbi_get(endpoint: str, params: dict) -> httpx.Response:
    # NCBI allows 3 requests/second without an API key.
    global _last_ncbi_call
    wait = 0.34 - (time.monotonic() - _last_ncbi_call)
    if wait > 0:
        time.sleep(wait)
    params = {"tool": "liftlab", **params}
    if config.CONTACT_EMAIL:
        params["email"] = config.CONTACT_EMAIL
    try:
        return _get(f"{EUTILS}/{endpoint}", params)
    finally:
        _last_ncbi_call = time.monotonic()


def _text(el: ET.Element | None) -> str | None:
    if el is None:
        return None
    text = "".join(el.itertext()).strip()
    return text or None


def _parse_pubmed_article(article: ET.Element) -> Paper | None:
    cit = article.find("MedlineCitation")
    art = cit.find("Article") if cit is not None else None
    if art is None:
        return None
    title = _text(art.find("ArticleTitle"))
    if not title:
        return None

    parts = []
    for ab in art.findall("Abstract/AbstractText"):
        text = _text(ab)
        if text:
            label = ab.get("Label")
            parts.append(f"{label}: {text}" if label else text)

    year = None
    pub_date = art.find("Journal/JournalIssue/PubDate")
    if pub_date is not None:
        raw = _text(pub_date.find("Year")) or _text(pub_date.find("MedlineDate")) or ""
        if m := re.search(r"\d{4}", raw):
            year = int(m.group())

    doi = None
    for aid in article.findall("PubmedData/ArticleIdList/ArticleId"):
        if aid.get("IdType") == "doi":
            doi = aid.text
    if not doi:
        for loc in art.findall("ELocationID"):
            if loc.get("EIdType") == "doi":
                doi = loc.text

    authors = []
    for a in art.findall("AuthorList/Author"):
        last, initials = _text(a.find("LastName")), _text(a.find("Initials"))
        if last:
            authors.append(f"{last} {initials}" if initials else last)

    pmid = _text(cit.find("PMID"))
    return Paper(
        title=title,
        source="pubmed",
        doi=normalize_doi(doi),
        pmid=pmid,
        year=year,
        abstract="\n".join(parts) or None,
        journal=_text(art.find("Journal/Title")),
        authors=authors,
        url=f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/",
    )


def fetch_pubmed(pmids: list[str]) -> list[Paper]:
    papers = []
    for i in range(0, len(pmids), 200):
        xml = _ncbi_get("efetch.fcgi", {"db": "pubmed", "id": ",".join(pmids[i:i + 200]), "retmode": "xml"}).text
        papers += [p for a in ET.fromstring(xml).findall("PubmedArticle") if (p := _parse_pubmed_article(a))]
    return papers


def search_pubmed(query: str, limit: int = 10) -> list[Paper]:
    ids = _ncbi_get("esearch.fcgi", {
        "db": "pubmed", "term": query, "retmax": limit, "sort": "relevance", "retmode": "json",
    }).json()["esearchresult"]["idlist"]
    return fetch_pubmed(ids) if ids else []


def pubmed_ids_for_dois(dois: list[str], batch: int = 40) -> list[str]:
    """PMIDs for whichever of these DOIs PubMed indexes (one esearch per batch)."""
    pmids: list[str] = []
    for i in range(0, len(dois), batch):
        term = " OR ".join(f"{d}[doi]" for d in dois[i:i + batch])
        pmids += _ncbi_get("esearch.fcgi", {
            "db": "pubmed", "term": term, "retmax": batch * 2, "retmode": "json",
        }).json()["esearchresult"]["idlist"]
    return pmids


SOURCES = {"openalex": search_openalex, "pubmed": search_pubmed}


# ── single-paper lookups (used by evals) ────────────────────────────────────

OPENALEX_SEARCH_TYPES = {"article", "review"}   # mirrors the type filter in search_openalex


def lookup_openalex_doi(doi: str) -> dict | None:
    """Return {id, title, type, has_abstract} for a DOI, or None if OpenAlex doesn't have it."""
    params = _openalex_params(select="id,display_name,type,abstract_inverted_index")
    try:
        w = _get(f"https://api.openalex.org/works/doi:{normalize_doi(doi)}", params).json()
    except httpx.HTTPStatusError as e:
        if e.response.status_code == 404:
            return None
        raise
    return {
        "id": w["id"].rsplit("/", 1)[-1],
        "title": w.get("display_name"),
        "type": w.get("type"),
        "has_abstract": bool(w.get("abstract_inverted_index")),
    }


def lookup_pubmed_doi(doi: str) -> str | None:
    """Return the PMID for a DOI, or None if PubMed doesn't index it."""
    ids = _ncbi_get("esearch.fcgi", {
        "db": "pubmed", "term": f"{normalize_doi(doi)}[doi]", "retmax": 1, "retmode": "json",
    }).json()["esearchresult"]["idlist"]
    return ids[0] if ids else None
