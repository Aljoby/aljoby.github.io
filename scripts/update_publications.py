#!/usr/bin/env python3
"""Add new publications to publications.json.

Looks up every work linked to the ORCID iD stored in publications.json, using
OpenAlex (authors, venue, year, DOI, arXiv) and the public ORCID record (to
catch anything OpenAlex has not linked yet). It then:

  * adds papers that are not on the site yet, in the "Recently added" group,
  * fills in a DOI or arXiv link that an existing entry is missing,
  * upgrades a preprint on the site once its published version appears.

It never deletes or reorders anything you have curated. Titles listed under
"exclude" in publications.json are always skipped.

Usage:
  python scripts/update_publications.py [--data publications.json] [--body pr-body.md]
  python scripts/update_publications.py --fixtures tests/fixtures   # offline test
"""
import argparse
import datetime
import difflib
import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

ME = "Walid Aljoby"
SKIP_TYPES = {"paratext", "dataset", "erratum", "retraction", "peer-review",
              "editorial", "dissertation", "other", "supplementary-materials"}
STOP = {"of", "on", "and", "the", "for", "in", "to", "a", "an", "&"}
DROP = {"ieee", "acm", "proceedings", "proc", "international", "annual", "usenix"}


# ---------- small helpers ----------

def norm(text):
    text = re.sub(r"^\s*poster\s*:\s*", "", text or "", flags=re.I)
    return re.sub(r"[^a-z0-9]", "", text.lower())


def words(text):
    text = re.sub(r"^\s*poster\s*:\s*", "", text or "", flags=re.I).lower()
    return {w for w in re.findall(r"[a-z0-9]+", text) if w not in STOP}


def prefix(text):
    m = re.match(r"^\s*(?:poster\s*:\s*)?([^:]{3,30}):", text or "", re.I)
    return norm(m.group(1)) if m else None


def same_title(a, b):
    na, nb = norm(a), norm(b)
    if not na or not nb:
        return False
    if na == nb or difflib.SequenceMatcher(None, na, nb).ratio() >= 0.92:
        return True
    wa, wb = words(a), words(b)
    overlap = len(wa & wb) / max(1, len(wa | wb))
    # Reworded versions of one paper, e.g. an arXiv title vs the journal title:
    # the same "Name:" before the colon and most of the words in common.
    if prefix(a) and prefix(a) == prefix(b) and overlap >= 0.5:
        return True
    return overlap >= 0.85


def arxiv_id(*texts):
    for t in texts:
        m = re.search(r"(?:arxiv[.:/]|abs/|pdf/)(\d{4}\.\d{4,5})", t or "", re.I)
        if m:
            return m.group(1)
    return None


def clean_doi(doi):
    if not doi:
        return None
    doi = re.sub(r"^https?://(dx\.)?doi\.org/", "", doi.strip(), flags=re.I)
    return doi or None


KNOWN = {
    "ieee internet of things journal": "IoT-J",
    "ieee/acm transactions on networking": "ToN",
    "ieee transactions on information forensics and security": "TIFS",
    "ieee transactions on dependable and secure computing": "TDSC",
    "ieee transactions on mobile computing": "TMC",
    "ieee communications surveys & tutorials": "COMST",
    "ieee networking letters": "NetLetters",
    "ieee network": "IEEE Network",
    "ieee access": "Access",
    "computer networks": "ComNet",
    "computers & security": "COSE",
    "ieee open journal of the communications society": "OJ-COMS",
    "ieee open journal of the computer society": "OJCS",
    "ieee internet of things magazine": "IoT Mag",
}


def tag_for(venue, kind):
    if kind == "p":
        return "arXiv"
    if venue.lower().strip() in KNOWN:
        return KNOWN[venue.lower().strip()]
    m = re.search(r"\(([A-Za-z][A-Za-z0-9\- ]{1,15})\)", venue)
    if m:
        return m.group(1)
    words = [w for w in re.findall(r"[A-Za-z][A-Za-z\-]*", venue)
             if w.lower() not in DROP and w.lower() not in STOP]
    if len(words) == 1:
        return words[0]
    return "".join(w[0].upper() for w in words)[:8] or "New"


def http_json(url, headers=None, tries=3):
    req = urllib.request.Request(url, headers={"User-Agent": "aljoby-site-updater",
                                               **(headers or {})})
    for i in range(tries):
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            if i == tries - 1:
                raise
        except urllib.error.URLError:
            if i == tries - 1:
                raise
        time.sleep(2 * (i + 1))
    return None


# ---------- sources ----------

class Live:
    def __init__(self, orcid, mailto):
        self.orcid, self.mailto = orcid, mailto

    def _oa(self, path, params=None):
        params = dict(params or {})
        if self.mailto:
            params["mailto"] = self.mailto
        q = ("?" + urllib.parse.urlencode(params)) if params else ""
        return http_json("https://api.openalex.org/" + path + q)

    def openalex_works(self):
        works, cursor = [], "*"
        while cursor:
            page = self._oa("works", {"filter": "author.orcid:" + self.orcid,
                                      "per-page": 100, "cursor": cursor})
            if not page:
                break
            works += page.get("results", [])
            cursor = page.get("meta", {}).get("next_cursor")
        return works

    def openalex_by_doi(self, doi):
        return self._oa("works/doi:" + urllib.parse.quote(doi, safe="/"))

    def orcid_works(self):
        return http_json("https://pub.orcid.org/v3.0/%s/works" % self.orcid,
                         {"Accept": "application/json"})


class Fixtures:
    def __init__(self, folder):
        self.folder = folder

    def _load(self, name):
        path = os.path.join(self.folder, name)
        if not os.path.exists(path):
            return None
        with open(path, encoding="utf-8") as f:
            return json.load(f)

    def openalex_works(self):
        return (self._load("openalex.json") or {}).get("results", [])

    def openalex_by_doi(self, doi):
        return (self._load("openalex_by_doi.json") or {}).get(doi.lower())

    def orcid_works(self):
        return self._load("orcid.json")


# ---------- conversion ----------

def canonical_name(name, author_orcid, data):
    variants = {norm(v) for v in data.get("name_variants", [])} | {norm(ME)}
    if author_orcid and author_orcid.rstrip("/").endswith(data["orcid"]):
        return ME
    if norm(name) in variants:
        return ME
    for s in data.get("students", []):
        if norm(s) == norm(name):
            return s
    return name


def from_openalex(w, data):
    if not w or w.get("type") in SKIP_TYPES:
        return None
    title = html.unescape(re.sub(r"<[^>]+>", "", w.get("display_name") or w.get("title") or "")).strip()
    if not title:
        return None
    loc = w.get("primary_location") or {}
    src = loc.get("source") or {}
    urls = [l.get("landing_page_url") or "" for l in (w.get("locations") or [])]
    urls += [l.get("pdf_url") or "" for l in (w.get("locations") or [])]
    doi = clean_doi(w.get("doi"))
    ax = arxiv_id(doi, *urls)
    if doi and doi.lower().startswith("10.48550/arxiv"):
        doi = None
    venue = src.get("display_name") or ""
    is_repo = src.get("type") == "repository" or "arxiv" in venue.lower()
    if w.get("type") == "preprint" or (is_repo and not doi):
        kind, venue = "p", "arXiv preprint"
    elif src.get("type") == "conference" or w.get("type") in ("book-chapter", "proceedings-article"):
        kind = "c"
    else:
        kind = "j"
    tag = tag_for(venue, kind)
    b = w.get("biblio") or {}
    bits = []
    if kind == "j" and b.get("volume"):
        bits.append("vol. " + str(b["volume"]))
    if kind == "j" and b.get("issue"):
        bits.append("no. " + str(b["issue"]))
    if b.get("first_page") and b.get("last_page") and b["first_page"] != b["last_page"]:
        bits.append("pp. %s–%s" % (b["first_page"], b["last_page"]))
    if bits and venue:
        venue += ", " + ", ".join(bits)
    authors = [canonical_name((a.get("author") or {}).get("display_name") or "",
                              (a.get("author") or {}).get("orcid"), data)
               for a in (w.get("authorships") or [])]
    p = {"t": title, "a": [a for a in authors if a], "v": venue or "Unknown venue",
         "tag": tag, "y": w.get("publication_year") or datetime.date.today().year,
         "k": kind, "g": "new"}
    if doi:
        p["doi"] = doi
    if ax:
        p["ax"] = ax
    return p


def from_orcid_summary(s):
    title = (((s.get("title") or {}).get("title") or {}).get("value") or "").strip()
    ids = ((s.get("external-ids") or {}).get("external-id") or [])
    doi = next((clean_doi(i.get("external-id-value")) for i in ids
                if (i.get("external-id-type") or "").lower() == "doi"), None)
    ax = None
    for i in ids:
        value = i.get("external-id-value") or ""
        url = ((i.get("external-id-url") or {}) or {}).get("value") or ""
        if (i.get("external-id-type") or "").lower() == "arxiv":
            value = "arxiv:" + re.sub(r"^arxiv:", "", value, flags=re.I)
        ax = ax or arxiv_id(value, url)
    url = ((s.get("url") or {}) or {}).get("value") or ""
    ax = ax or arxiv_id(doi, url)
    if doi and doi.lower().startswith("10.48550/arxiv"):
        doi = None
    year = (((s.get("publication-date") or {}).get("year") or {}).get("value"))
    venue = ((s.get("journal-title") or {}) or {}).get("value") or ""
    wtype = (s.get("type") or "").lower()
    arxiv_venue = "arxiv" in venue.lower() or "corr" == venue.lower().strip()
    kind = ("p" if wtype == "preprint" or arxiv_venue or (ax and not doi)
            else ("c" if "conference" in wtype else "j"))
    if kind == "p":
        venue = "arXiv preprint"
    return title, doi, ax, {"t": title, "a": [], "v": venue or "Unknown venue",
                            "tag": tag_for(venue, kind), "y": int(year) if year else datetime.date.today().year,
                            "k": kind, "g": "new", **({"doi": doi} if doi else {}), **({"ax": ax} if ax else {})}


# ---------- merge ----------

def find_existing(p, pubs):
    for e in pubs:
        if p.get("doi") and e.get("doi") and p["doi"].lower() == e["doi"].lower():
            return e
        if p.get("ax") and e.get("ax") and p["ax"] == e["ax"]:
            return e
    matches = [e for e in pubs if same_title(p["t"], e["t"])]
    if len(matches) == 1:
        return matches[0]
    if matches:  # several entries share a title (e.g. conference + extended journal)
        return matches[0] if not p.get("doi") else next(
            (e for e in matches if not e.get("doi")), matches[0])
    return None


def merge(found, data):
    pubs = data["pubs"]
    excluded = [x for x in data.get("exclude", [])]
    added, changed = [], []
    for p in found:
        if any(same_title(p["t"], x) for x in excluded):
            continue
        e = find_existing(p, pubs + added)
        if e is None:
            added.append(p)
            continue
        notes = []
        if e.get("k") == "p" and p["k"] != "p" and p.get("doi"):
            for key in ("doi", "v", "tag", "k", "y"):
                e[key] = p[key]
            notes.append("now published in %s" % p["v"])
        else:
            if p.get("doi") and not e.get("doi") and p["k"] == e.get("k"):
                e["doi"] = p["doi"]
                notes.append("added DOI")
        if p.get("ax") and not e.get("ax"):
            e["ax"] = p["ax"]
            notes.append("added arXiv link")
        if notes and e not in added:
            changed.append((e, notes))
    # prefer published version over a preprint when both are new
    final = []
    for p in sorted(added, key=lambda x: x["k"] == "p"):
        twin = next((q for q in final if same_title(q["t"], p["t"])), None)
        if twin:
            if p.get("ax") and not twin.get("ax"):
                twin["ax"] = p["ax"]
            continue
        final.append(p)
    final.sort(key=lambda x: -int(x["y"]))
    data["pubs"] = final + pubs
    return final, changed


# ---------- output ----------

def dump(data):
    head = {k: v for k, v in data.items() if k != "pubs"}
    text = json.dumps(head, indent=2, ensure_ascii=False)[:-2]
    lines = ",\n".join("    " + json.dumps(p, ensure_ascii=False, separators=(",", ":"))
                       for p in data["pubs"])
    return text + ',\n  "pubs": [\n' + lines + "\n  ]\n}\n"


def body(added, changed):
    out = ["The weekly check of ORCID and OpenAlex found changes to your publication list.", ""]
    if added:
        out += ["### New papers", "",
                "These are in the **Recently added** group. To file one under a topic, change its "
                '`"g": "new"` in `publications.json` to one of the group keys (`ibn`, `sec`, `iot`, '
                '`sdn`, `early`). Check the short venue `"tag"` too.', ""]
        for p in added:
            who = ", ".join(p["a"]) if p["a"] else "_authors not listed; please add them_"
            out.append("- **%s** (%s, %s). %s" % (p["t"], p["v"], p["y"], who))
        out.append("")
    if changed:
        out += ["### Updated entries", ""]
        for e, notes in changed:
            out.append("- **%s**: %s" % (e["t"], "; ".join(notes)))
        out.append("")
    out += ["Anything that should not be on the site: close this pull request, and add its title "
            'to `"exclude"` in `publications.json` so it is not suggested again.']
    return "\n".join(out) + "\n"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default="publications.json")
    ap.add_argument("--body", default="pr-body.md")
    ap.add_argument("--fixtures")
    args = ap.parse_args()

    with open(args.data, encoding="utf-8") as f:
        data = json.load(f)
    src = Fixtures(args.fixtures) if args.fixtures else Live(data["orcid"], os.environ.get("OPENALEX_MAILTO", ""))

    found, seen_dois = [], set()
    for w in src.openalex_works():
        p = from_openalex(w, data)
        if p:
            found.append(p)
            if p.get("doi"):
                seen_dois.add(p["doi"].lower())

    orcid = src.orcid_works() or {}
    for group in orcid.get("group", []):
        summary = (group.get("work-summary") or [{}])[0]
        title, doi, ax, fallback = from_orcid_summary(summary)
        if not title or (doi and doi.lower() in seen_dois):
            continue
        lookup = doi or ("10.48550/arXiv." + ax if ax else None)
        p = from_openalex(src.openalex_by_doi(lookup), data) if lookup else None
        found.append(p or fallback)
        if doi:
            seen_dois.add(doi.lower())

    added, changed = merge(found, data)
    flag = os.environ.get("GITHUB_OUTPUT")
    if not added and not changed:
        print("No new publications.")
        if flag:
            with open(flag, "a") as f:
                f.write("changed=false\n")
        return 0

    data["updated"] = datetime.date.today().isoformat()
    with open(args.data, "w", encoding="utf-8") as f:
        f.write(dump(data))
    text = body(added, changed)
    with open(args.body, "w", encoding="utf-8") as f:
        f.write(text)
    print(text)
    if flag:
        with open(flag, "a") as f:
            f.write("changed=true\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
