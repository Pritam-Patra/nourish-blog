"""
Finds peer-reviewed research for an article, so health and nutrition
statements are backed by real, citable studies instead of the model's
memory.

Source: Europe PMC's free REST API (covers PubMed/MEDLINE plus PMC; no
key, no account). Only papers returned by this search may be cited --
the article prompt gets their abstracts and refers to them as [1]..[n],
and the reference list is built here from the API's own metadata, so a
citation can never point at an invented paper.

Selection favours systematic reviews, meta-analyses and clinical trials
in humans, from 2010 onwards, with an abstract.
"""

import re

import requests

EUROPE_PMC = "https://www.ebi.ac.uk/europepmc/webservices/rest/search"
HEADERS = {"User-Agent": "NourishBlog/1.0 (evidence lookup)"}
MAX_PAPERS = 4
ABSTRACT_CHARS = 1100

_STRONG = ("systematic review", "meta-analysis", "randomized controlled trial", "review")


def _search(query: str, size: int = 25) -> list[dict]:
    q = (f"({query}) AND HAS_ABSTRACT:y AND LANG:eng AND SRC:MED "
         f"AND PUB_YEAR:[2010 TO 2030] NOT PUB_TYPE:\"retracted publication\"")
    try:
        r = requests.get(EUROPE_PMC, params={
            "query": q, "format": "json", "resultType": "core", "pageSize": size,
        }, headers=HEADERS, timeout=30)
        r.raise_for_status()
        return r.json().get("resultList", {}).get("result", [])
    except (requests.RequestException, ValueError) as e:
        print(f"[research] search failed for {query!r}: {e}")
        return []


def _score(p: dict) -> float:
    types = " ".join(p.get("pubTypeList", {}).get("pubType", [])).lower()
    title = (p.get("title") or "").lower()
    score = 0.0
    if "meta-analysis" in types or "meta-analysis" in title:
        score += 3
    if "systematic review" in types or "systematic review" in title:
        score += 3
    if "randomized controlled trial" in types or "randomized" in title or "randomised" in title:
        score += 2
    if "review" in types:
        score += 1
    # Animal/cell studies are weak evidence for a food blog's claims.
    text = title + " " + (p.get("abstractText") or "")[:600].lower()
    if re.search(r"\b(rats?|mice|murine|in vitro|cell line|zebrafish)\b", text):
        score -= 3
    # Farming / plant-science papers say nothing about eating the food.
    if re.search(r"\b(genom\w*|cultivars?|crops?|yields?|soil|breeding|pathogens?|germplasm|agronom\w*|"
                 r"disease resistance|seedlings?|drought)\b", title):
        score -= 5
    try:
        score += min(int(p.get("citedByCount") or 0), 200) / 100
        score += (int(p.get("pubYear") or 2010) - 2010) / 15
    except ValueError:
        pass
    return score


def _clean(text: str) -> str:
    text = re.sub(r"<[^>]+>", " ", text or "")
    return re.sub(r"\s+", " ", text).strip()


def _authors(p: dict) -> str:
    names = [a.strip() for a in (p.get("authorString") or "").rstrip(".").split(",") if a.strip()]
    if not names:
        return "Unknown authors"
    return names[0] + (" et al." if len(names) > 2 else (", " + names[1] if len(names) == 2 else ""))


def find_papers(queries: list[str], must: list[str] | None = None, limit: int = MAX_PAPERS) -> list[dict]:
    """Runs each query, merges, ranks, returns up to `limit` papers as
    {n, title, authors, journal, year, doi, url, abstract, kind}.
    `must`: words of which at least one has to appear in the paper's
    title (the food itself), so loosely related papers are dropped."""
    must = [m.lower() for m in (must or []) if m.strip()]
    seen, pool = set(), []
    for q in queries:
        results = _search(q)
        for rank, p in enumerate(results):
            key = p.get("doi") or p.get("pmid") or p.get("id")
            if not key or key in seen or not p.get("abstractText"):
                continue
            title = (p.get("title") or "").lower()
            if must and not any(re.search(r"\b" + re.escape(m), title) for m in must):
                continue
            seen.add(key)
            # Europe PMC returns results by relevance; keep that signal.
            p["_rel"] = 4 * (1 - rank / max(len(results), 1))
            pool.append(p)
    pool.sort(key=lambda p: _score(p) + p["_rel"], reverse=True)
    papers = []
    for p in pool:
        if _score(p) < 0:
            continue
        doi = p.get("doi")
        pmid = p.get("pmid")
        url = f"https://doi.org/{doi}" if doi else (f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/" if pmid else "")
        if not url:
            continue
        types = " ".join(p.get("pubTypeList", {}).get("pubType", [])).lower()
        kind = next((k for k in _STRONG if k in types or k in (p.get("title") or "").lower()), "study")
        papers.append({
            "n": len(papers) + 1,
            "title": _clean(p.get("title")).rstrip("."),
            "authors": _authors(p),
            "journal": _clean(p.get("journalTitle") or (p.get("journalInfo", {}).get("journal", {}) or {}).get("title", "")),
            "year": str(p.get("pubYear") or ""),
            "doi": doi or "",
            "url": url,
            "kind": kind,
            "abstract": _clean(p.get("abstractText"))[:ABSTRACT_CHARS],
        })
        if len(papers) >= limit:
            break
    return papers


def research_context(papers: list[dict]) -> str:
    """The block given to the writer model."""
    lines = []
    for p in papers:
        lines.append(f"[{p['n']}] {p['title']} -- {p['journal']}, {p['year']} ({p['kind']})\n"
                     f"Abstract: {p['abstract']}")
    return "\n\n".join(lines)


def cited_numbers(body: str) -> set[int]:
    nums = set()
    for group in re.findall(r"\[(\d+(?:\s*[,–-]\s*\d+)*)\]", body):
        for part in re.split(r"\s*,\s*", group):
            if re.search(r"[–-]", part):
                a, b = re.split(r"\s*[–-]\s*", part)[:2]
                nums.update(range(int(a), int(b) + 1))
            else:
                nums.add(int(part))
    return nums


def strip_bad_citations(body: str, valid: set[int]) -> str:
    """Removes citation markers that don't point at a real paper (and
    stray markdown reference lists the model may add on its own)."""
    def fix(m):
        nums = [int(x) for x in re.findall(r"\d+", m.group(1))]
        keep = [n for n in nums if n in valid]
        return "[" + ", ".join(map(str, keep)) + "]" if keep else ""
    body = re.sub(r"\[(\d+(?:\s*[,–-]\s*\d+)*)\]", fix, body)
    body = re.split(r"\n#{2,3}\s*(References|Sources|Citations)\b", body, flags=re.I)[0].rstrip()
    return re.sub(r" +([.,;])", r"\1", body)


def finalize_citations(body: str, papers: list[dict]) -> tuple[str, list[dict]]:
    """Drops invalid markers, renumbers the cited papers 1..n in order of
    first appearance, and turns each marker into a link to its entry in
    the reference list. Returns (body, cited_papers)."""
    by_n = {p["n"]: p for p in papers}
    body = strip_bad_citations(body, set(by_n))
    order = []
    for group in re.findall(r"\[(\d+(?:\s*[,\u2013-]\s*\d+)*)\]", body):
        for n in sorted(cited_numbers("[" + group + "]")):
            if n in by_n and n not in order:
                order.append(n)
    new = {old: i + 1 for i, old in enumerate(order)}

    def relink(m):
        nums = sorted({new[n] for n in cited_numbers(m.group(0)) if n in new})
        return " ".join(f"[[{n}]](#ref-{n})" for n in nums)
    body = re.sub(r"\[(\d+(?:\s*[,\u2013-]\s*\d+)*)\]", relink, body)
    cited = []
    for old in order:
        p = dict(by_n[old])
        p["n"] = new[old]
        p.pop("abstract", None)
        cited.append(p)
    return body, cited
