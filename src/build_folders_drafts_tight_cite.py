#!/usr/bin/env python3
"""
build_folder_drafts.py
──────────────────────────────────────────────────────────────────────────────
Step 2 of 2:
- Walk per-input folders produced by the extractor (e.g., "... (introductions)").
- Load introductions_full.parquet.
- Assemble a combined Markdown draft using sentence-transformers (if available)
  or TF-IDF fallback.
- Prune references to only those cited in the draft.
- Write <md-draft> into each folder.

Usage example:
  python build_folder_drafts.py --outdir "C:\\Users\\Preetham\\Downloads" --md-draft draft_introduction.md

Optional:
  --inputs lets you target a subset of folders by exact names (without the "(introductions)" suffix).
"""
import datetime
import time
import argparse
import random
import pathlib
import re, math
import json
import sys
import requests
import pandas as pd
from typing import Dict, List, Tuple, Set

# -------- sentence selection (moved out of extractor) ------------------------

try:
    from sentence_transformers import SentenceTransformer, util as st_util  # noqa: F401
    _HAS_ST = True
except Exception:
    _HAS_ST = False

from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics.pairwise import cosine_similarity

try:
    from rapidfuzz.fuzz import partial_ratio
    _HAS_RF = True
except Exception:
    _HAS_RF = False

_CITE_GROUP_RE = re.compile(r"\[@([^\]]+)\]")  # matches [@b1], [@b1; @b2], [@x, @y]
_ID_SPLIT_RE   = re.compile(r"[;,]")

_DEF_PARA_SPLIT = re.compile(r"\n\s*\n+|(?<=\.)\s{2,}(?=[A-Z])")
_DEF_SENT_SPLIT = re.compile(r"(?<!\b[A-Z])[.?!]\s+(?=[A-Z])")

_SECTION_CUES = {
    "background":  ["overview", "background", "literature", "prior work", "has been studied",
                    "in recent years", "in the past decade", "has attracted", "related work"],
    "problem":     ["challenge", "problem", "bottleneck", "however", "nevertheless",
                    "remains difficult", "not trivial", "limitations of", "still an issue"],
    "data":        ["dataset", "data scarcity", "ground truth", "annotation", "label", "imbalance",
                    "synthetic", "augmentation", "GAN", "DCGAN", "stable diffusion", "data generation"],
    "method":      ["we propose", "this paper proposes", "framework", "pipeline", "method",
                    "algorithm", "model", "approach", "architecture", "network", "architecture"],
    "results":     ["results show", "we demonstrate", "evaluate", "performance", "accuracy",
                    "precision", "f1", "IoU", "experiment", "ablation", "outperform"],
    "gap":         ["to the best of", "few studies", "little attention", "rarely", "open question",
                    "underexplored", "lack of", "not addressed"],
    "contrib":     ["our contributions", "this work makes", "we make the following",
                    "in summary, we", "this study presents", "we introduce"],
}

_BIB_JOURNAL_HINTS = {"journal", "transactions", "proceedings of", "magazine", "letters"}
_CONF_TOKENS = {"conference", "cvpr", "iccv", "eccv", "neurips", "nips", "icml", "kdd", "aaai", "ijcai"}

# polite defaults
_USER_AGENT = "DraftBib/1.0 (+https://example.org) "
_DOI_HEADERS = {
    "Accept": "application/x-bibtex; charset=utf-8",
    "User-Agent": _USER_AGENT
}

def _sleep_backoff(attempt):
    time.sleep(min(1.0 * (2 ** attempt), 8.0))

def _best_title(meta: dict) -> str:
    t = (meta.get("title") or "").strip()
    # try to trim trailing subtitles after colon if super long
    return t if len(t) < 220 else t.split(":")[0].strip()

def _lookup_doi_via_crossref(meta: dict, mailto: str) -> str | None:
    """Return a DOI string or None using Crossref Works search."""
    title = _best_title(meta)
    if not title:
        return None
    params = {
        "query.bibliographic": title,
        "rows": 3
    }
    first_author = ""
    authors = meta.get("authors") or []
    if authors:
        # Crossref recommends query.author with a single name token
        first_author = authors[0].split()[-1]
        params["query.author"] = first_author
    headers = {"User-Agent": _USER_AGENT + f" mailto:{mailto}"}
    url = "https://api.crossref.org/works"
    for attempt in range(3):
        try:
            r = requests.get(url, params=params, headers=headers, timeout=12)
            if r.status_code == 200:
                items = (r.json().get("message", {}).get("items") or [])
                # pick the highest score that fuzzy-matches the title
                for it in items:
                    doi = (it.get("DOI") or "").strip()
                    if doi:
                        return doi
            elif r.status_code in (429, 503):
                _sleep_backoff(attempt)
                continue
            else:
                break
        except Exception:
            _sleep_backoff(attempt)
    return None

def _fetch_bibtex_online(meta: dict, mailto: str) -> str | None:
    """
    Prefer DOI content negotiation. If DOI missing, try to find one on Crossref,
    then resolve. Returns a BibTeX string or None.
    """
    doi = (meta.get("doi") or "").strip()
    if not doi:
        doi = _lookup_doi_via_crossref(meta, mailto=mailto) or ""

    if not doi:
        return None

    url = f"https://doi.org/{doi}"
    headers = dict(_DOI_HEADERS)
    headers["User-Agent"] = headers["User-Agent"] + f" mailto:{mailto}"
    for attempt in range(3):
        try:
            r = requests.get(url, headers=headers, timeout=12, allow_redirects=True)
            if r.status_code == 200 and r.text.strip().startswith("@"):
                return r.text.strip()
            elif r.status_code in (429, 503):
                _sleep_backoff(attempt)
                continue
            else:
                break
        except Exception:
            _sleep_backoff(attempt)
    return None

def _latex_escape(s: str) -> str:
    # conservative LaTeX escaping to avoid breaking BibTeX
    if not s:
        return ""
    s = s.replace("\\", "\\textbackslash{}")
    s = s.replace("{", "\\{").replace("}", "\\}")
    s = s.replace("%", "\\%").replace("&", "\\&").replace("#", "\\#").replace("_", "\\_")
    s = s.replace("$", "\\$").replace("^", "\\^{}").replace("~", "\\~{}")
    return s

def _bib_authors(authors: list[str] | None) -> str:
    if not authors:
        return ""
    # assume "First Last" tokens; BibTeX likes "Last, First" joined with ' and '
    out = []
    for a in authors:
        a = a.strip()
        if not a:
            continue
        parts = a.split()
        if len(parts) >= 2:
            last = parts[-1]
            first = " ".join(parts[:-1])
            out.append(f"{_latex_escape(last)}, {_latex_escape(first)}")
        else:
            out.append(_latex_escape(a))
    return " and ".join(out)

def _guess_entry_type(meta: dict) -> str:
    # prefer any explicit type if your extractor stored one
    t = (meta.get("entry_type") or meta.get("type") or "").lower()
    if t in {"article","inproceedings","conference","proceedings","book","phdthesis","techreport","misc"}:
        return "inproceedings" if t == "conference" else ("article" if t == "proceedings" else t)

    v = (meta.get("venue") or "").lower()
    title = (meta.get("title") or "").lower()
    if any(tok in v for tok in _CONF_TOKENS) or any(tok in title for tok in _CONF_TOKENS):
        return "inproceedings"
    if any(h in v for h in _BIB_JOURNAL_HINTS):
        return "article"
    # default fallback
    return "misc"

def _bibtex_from_meta(cid: str, meta: dict, bib_source: str = "local", mailto: str = "") -> str:
    """
    1) If meta carries 'bibtex'/'raw_bibtex', use verbatim.
    2) Else (optionally) try the web (DOI -> BibTeX; Crossref fallback).
    3) Else synthesize conservative BibTeX from available fields.
    """
    raw = (meta.get("bibtex") or meta.get("raw_bibtex") or "").strip()
    if raw:
        return raw if raw.lstrip().startswith("@") else f"% {cid}\n{raw}"

    # --- NEW: online path when requested ---
    if bib_source in ("web", "local-then-web"):
        bib_online = _fetch_bibtex_online(meta, mailto=mailto)  # may be None
        if bib_online:
            # normalize key to your local id (optional)
            try:
                # replace the entry key between '{' and first ','
                import re as _re
                bib_online = _re.sub(r"^(@[a-zA-Z]+)\{[^,]+,", r"\1{" + cid + ",", bib_online, count=1)
            except Exception:
                pass
            return bib_online

    et = _guess_entry_type(meta)
    key = cid

    authors = _bib_authors(meta.get("authors"))
    title   = _latex_escape(meta.get("title", ""))
    venue   = _latex_escape(meta.get("venue", ""))
    year    = "".join([c for c in str(meta.get("year","")) if c.isdigit()])
    doi     = (meta.get("doi") or "").strip()
    url     = (meta.get("url") or "").strip()
    vol     = (meta.get("volume") or "").strip()
    num     = (meta.get("number") or meta.get("issue") or "").strip()
    pages   = (meta.get("pages") or "").strip()
    publisher = _latex_escape(meta.get("publisher", ""))

    lines = [f"@{et}{{{key},"]
    if authors:   lines.append(f"  author = {{{authors}}},")
    if title:     lines.append(f"  title = {{{title}}},")
    if et == "article" and venue:       lines.append(f"  journal = {{{venue}}},")
    if et == "inproceedings" and venue: lines.append(f"  booktitle = {{{venue}}},")
    if publisher: lines.append(f"  publisher = {{{publisher}}},")
    if year:      lines.append(f"  year = {{{year}}},")
    if vol:       lines.append(f"  volume = {{{_latex_escape(vol)}}},")
    if num:       lines.append(f"  number = {{{_latex_escape(num)}}},")
    if pages:     lines.append(f"  pages = {{{_latex_escape(pages)}}},")
    if doi:       lines.append(f"  doi = {{{doi}}},")
    if url and not doi:  # keep url only when DOI absent to avoid duplication noise
        lines.append(f"  url = {{{_latex_escape(url)}}},")
    lines.append("}")
    return "\n".join(lines)

def _now():
    return datetime.datetime.now().strftime("[%Y-%m-%d %H:%M:%S]")

def _sent_embedder():
    # returns (encode, is_torch) where encode(list[str]) -> 2D array-like
    if _HAS_ST:
        model = SentenceTransformer("all-MiniLM-L6-v2")
        def encode(xs):
            return model.encode(xs, convert_to_tensor=False, normalize_embeddings=True)
        return encode, True
    else:
        vec = TfidfVectorizer(max_df=0.9, min_df=1, ngram_range=(1,2))
        def encode(xs):
            X = vec.fit_transform(xs)
            # l2-normalize rows to mimic cosine on dot
            from sklearn.preprocessing import normalize
            return normalize(X).toarray()
        return encode, False

def _split_paragraphs(text: str) -> list[str]:
    if not text:
        return []
    # keep citations, normalize whitespace
    t = re.sub(r"[ \t]+", " ", text).strip()
    paras = [p.strip() for p in re.split(_DEF_PARA_SPLIT, t) if p.strip()]
    # filter too-short and boilerplate-ish bits
    out = []
    for p in paras:
        if len(p.split()) < 12:
            continue
        # avoid single-sentence fragments starting with "This/These/It"
        if re.match(r"^(This|These|It)\b", p):
            continue
        out.append(p)
    return out

def _bucket_for_para(p: str) -> str:
    # rule-based cues first
    low = p.lower()
    for bucket, cues in _SECTION_CUES.items():
        for c in cues:
            if c in low:
                return bucket
    # fallback: heuristics by verbs/nouns
    if re.search(r"\b(we|this paper|this study)\s+(propose|introduce|present)\b", low):
        return "method"
    if re.search(r"\b(results|we (show|demonstrate)|improve|outperform)\b", low):
        return "results"
    if re.search(r"\b(contribution|in summary)\b", low):
        return "contrib"
    if re.search(r"\b(dataset|annotation|ground[- ]?truth|synthetic|augmentation)\b", low):
        return "data"
    if re.search(r"\b(however|nevertheless|remains|challenge|difficult)\b", low):
        return "problem"
    return "background"

def _mmr_select(paras: list[str], k: int, lambda_=0.7):
    """Maximal Marginal Relevance over paragraph embeddings."""
    if not paras:
        return []
    encode, _ = _sent_embedder()
    E = encode(paras)
    import numpy as np
    centroid = E.mean(axis=0, keepdims=True)
    rel = (E @ centroid.T).ravel()  # cosine since rows are normalized
    selected = []
    avail = set(range(len(paras)))
    while avail and len(selected) < min(k, len(paras)):
        if not selected:
            i = int(max(avail, key=lambda j: float(rel[j])))
            selected.append(i); avail.remove(i); continue
        def score(j):
            sim_to_sel = max(float(E[j] @ E[s]) for s in selected) if selected else 0.0
            return lambda_ * float(rel[j]) - (1 - lambda_) * sim_to_sel
        i = int(max(avail, key=score))
        selected.append(i); avail.remove(i)
    return selected

def _smooth(par: str) -> str:
    # micro-edits: fix odd citation spacing, ensure end punctuation.
    s = re.sub(r"\s*\[\s*@","\ [@", par)  # keep [@id] intact but normalized
    s = re.sub(r"\s+", " ", s).strip()
    if not s.endswith((".", ":", ";")):
        s += "."
    return s

def _rng(llm_cfg: dict | None) -> random.Random:
    """
    Small helper: returns a Random() seeded by llm_cfg['seed'] if present,
    otherwise time-based for run-to-run variety.
    """
    seed = (llm_cfg or {}).get("seed", None)
    return random.Random(seed if seed is not None else time.time_ns())

def format_bib_entry(meta: Dict) -> str:
    authors = meta.get("authors") or []
    if len(authors) > 4:
        auth_str = f"{authors[0]} et al."
    else:
        auth_str = ", ".join(authors)
    parts = []
    if auth_str:
        parts.append(auth_str)
    if meta.get("title"):
        parts.append(f"“{meta['title']}”")
    if meta.get("venue"):
        parts.append(meta["venue"])
    if meta.get("year"):
        parts.append(meta["year"])
    if meta.get("doi"):
        parts.append(f"doi:{meta['doi']}")
    elif meta.get("url"):
        parts.append(meta["url"])
    return ", ".join(parts)

def split_sentences(text: str) -> List[str]:
    if not text:
        return []
    t = re.sub(r"\s+", " ", text).strip()
    sents = re.split(_DEF_SENT_SPLIT, t)
    return [s.strip() for s in sents if s.strip()]

def _has_cite(s: str) -> bool:
    return bool(re.search(r"\[@[^\]]+\]", s))

def _to_snippets(intro_md: str) -> List[str]:
    """Turn an intro into short, citation-rich snippets (1–2 sentences)."""
    out = []
    for p in _split_paragraphs(intro_md):
        sents = split_sentences(p)
        if not sents: 
            continue
        # prefer the first two sentences; pull any that carry [@id]
        primary = " ".join(sents[:2]).strip()
        if primary:
            out.append(primary)
        # add any additional citation-bearing sentences as backup evidence
        for s in sents[2:]:
            if _has_cite(s):
                out.append(s.strip())
    return [s for s in out if len(s.split()) >= 8]

def _shard_by_words(snippets: List[str], shard_words: int) -> List[List[str]]:
    """Greedy pack snippets into shards ~<= shard_words each (by whitespace word count)."""
    shards, cur, w = [], [], 0
    # Prioritize citation-bearing, then diversity (shorter snippets first)
    snippets = sorted(snippets, key=lambda s: (_has_cite(s), -len(s)), reverse=True)
    for s in snippets:
        n = len(s.split())
        if w + n > shard_words and cur:
            shards.append(cur); cur, w = [], 0
        cur.append(s); w += n
    if cur:
        shards.append(cur)
    return shards

def pack_to_token_budget(snippets, budget_tokens=180000, encoder_name="o200k_base"):
    import tiktoken
    enc = tiktoken.get_encoding(encoder_name)
    out, total = [], 0
    for s in snippets:
        n = len(enc.encode(s))
        if total + n > budget_tokens: break
        out.append(s); total += n
    return out, total

def _summarize_with_llm(snippets: List[str], target_words: int, llm_cfg: Dict, forbid_contrib=True) -> str:
    allowed_ids = sorted(set(re.findall(r"\[@([A-Za-z0-9:_\\-]+)\]", " ".join(snippets))))

    # --- NEW: budget & packing ---
    enc_name = _encoder_name_for(llm_cfg.get("provider","openai"), llm_cfg.get("model",""))
    ctx_tokens = _model_ctx_tokens(llm_cfg.get("provider","openai"), llm_cfg.get("model",""))
    # ~1.6 tokens/word; still respects a larger --llm-max-tokens if you pass one
    out_tokens = max(llm_cfg.get("max_tokens", 1200), int(target_words * 2.0))
    safety = 2000  # buffer for system text, JSON, etc.

    header = f"""
Write a concise academic summary (~{target_words} words) using ONLY the facts in the EVIDENCE.
Keep inline citations and use ONLY these IDs: {", ".join(allowed_ids) if allowed_ids else "(none)"}.
Do not invent citations or facts. {'Do not include a “Contributions” section.' if forbid_contrib else ''}

Style:
- Smooth, connected prose (no bullets), neutral scientific tone.
- Natural transitions—no canned openers like “Background.” or “In this work…”.
- Integrate citations [@id] where the evidence supports a claim.

EVIDENCE (verbatim fragments; may include [@id]):
\"\"\" 
""".strip()

    header_tokens = _count_tokens(header, enc_name)
    budget_for_evidence = max(0, ctx_tokens - out_tokens - safety - header_tokens - 10)

    # pack the EVIDENCE
    evidence_packed, _ = pack_to_token_budget(snippets, budget_tokens=budget_for_evidence, encoder_name=enc_name)

    prompt = header + "\n" + "\n".join(evidence_packed) + '\n\"\"\"\n\nOutput one paragraph of prose.'

    text = _llm_call(prompt,
                     provider=llm_cfg.get("provider","openai"),
                     model=llm_cfg.get("model","gpt-4.1-mini"),
                     max_tokens=llm_cfg.get("max_tokens", 1200),
                     temperature=llm_cfg.get("temperature", 0.2))
    return re.sub(r"\s+", " ", (text or "").strip())


def _extractive_summary(snippets: List[str], target_words: int) -> str:
    """Local fallback: MMR pick + stitching without any LLM."""
    if not snippets:
        return ""
    idx = _mmr_select(snippets, k=max(3, min(len(snippets), math.ceil(target_words/90))), lambda_=0.72)
    chosen = [_smooth(snippets[i]) for i in idx]
    out, w = [], 0
    for c in chosen:
        n = len(c.split())
        if w + n > target_words and w > 0:
            break
        out.append(c); w += n
    return " ".join(out).strip()

def _merge_ids_text(*texts: str) -> List[str]:
    """Return text chunks ensuring we carry over citation-bearing lines."""
    out = []
    for t in texts:
        if not t: 
            continue
        # split by sentences to keep cites close
        out.extend(split_sentences(t))
    # prefer sentences with citations, keep others for glue
    cites = [s for s in out if _has_cite(s)]
    rest  = [s for s in out if not _has_cite(s)]
    return cites + rest

def _llm_call(prompt: str, provider: str, model: str, max_tokens: int, temperature: float) -> str:
    """
    Minimal provider-agnostic wrapper.
    Requires env var:
      - OPENAI_API_KEY for provider='openai'
      - ANTHROPIC_API_KEY for provider='anthropic'
    """
    import os
    if provider == "openai":
        # minimal, forward-compatible call shape
        from openai import OpenAI
        client = OpenAI(api_key=os.getenv("OPENAI_API_KEY"))
        resp = client.chat.completions.create(
            model=model,
            temperature=temperature,
            max_tokens=max_tokens,
            messages=[{"role":"system","content":"You are a meticulous scientific writer."},
                      {"role":"user","content": prompt}]
        )
        return resp.choices[0].message.content.strip()
    elif provider == "anthropic":
        import anthropic
        client = anthropic.Anthropic(api_key=os.getenv("ANTHROPIC_API_KEY"))
        msg = client.messages.create(
            model=model,
            max_tokens=max_tokens,
            temperature=temperature,
            messages=[{"role":"user","content": prompt}]
        )
        return "".join([b.text for b in msg.content if hasattr(b, "text")]).strip()
    else:
        raise ValueError("Unknown provider")

def _make_planner_notes(buckets: dict[str, list[str]], max_words: int) -> tuple[str, list[str]]:
    """
    Turn buckets into a compact outline + small evidence snippets with citations.
    Returns (outline_notes, evidence_snippets).
    """
    outline_order = ["background","problem","data","method","results","gap"]  # no 'contrib'
    notes = []
    evidence = []

    # NEW: scale how many paras per bucket with requested length
    # ~2000 words target → up to ~4 per bucket; ~900 → ~2.
    per_bucket = max(1, min(4, round(max_words / 600)))

    # NEW: scale snippet cap length (keep citations, don’t over-trim)
    # 120 was too limiting for long drafts.
    snippet_cap = 200 if max_words <= 1000 else 280

    for b in outline_order:
        paras = buckets.get(b, [])
        if not paras:
            continue
        # take up to per_bucket paras using MMR to avoid redundancy
        sel = _mmr_select(paras, k=min(per_bucket, len(paras)), lambda_=0.72)
        picked = [paras[i] for i in sel]
        for p in picked:
            sents = split_sentences(p)
            seed = " ".join(sents[:2]).strip()
            notes.append(f"- {seed}")
            # keep a trimmed evidence snippet (<snippet_cap words)
            words = seed.split()
            if len(words) > snippet_cap:
                seed = " ".join(words[:snippet_cap]) + " …"
            evidence.append(seed)

    notes.insert(0, f"(Write a single coherent introduction in <= {max_words} words. No 'Contributions' section.)")
    return "\n".join(notes), evidence

def _encoder_name_for(provider: str, model: str) -> str:
    # OpenAI GPT-4.1 family uses o200k_base; for others fall back to cl100k_base
    if provider == "openai" and "4.1" in (model or ""):
        return "o200k_base"
    return "cl100k_base"  # reasonable proxy for most tokenizers in practice

def _model_ctx_tokens(provider: str, model: str) -> int:
    # conservative defaults; adjust if you know exact windows
    if provider == "openai" and "4.1" in (model or ""):
        return 1_000_000
    # e.g., Anthropic Claude 3.5 Sonnet ~200k
    return 200_000

def _count_tokens(s: str, enc_name: str) -> int:
    try:
        import tiktoken
        enc = tiktoken.get_encoding(enc_name)
        return len(enc.encode(s))
    except Exception:
        # fallback heuristic: ~1.3 tokens/word
        return int(len(s.split()) * 1.3)

def _norm_ws(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").strip())

def _extract_ids_from_group(group_text: str) -> List[str]:
    return [p.strip().lstrip("@") for p in _ID_SPLIT_RE.split(group_text) if p.strip()]

def _build_evidence(sent_snippets: List[str]) -> Tuple[List[str], List[Set[str]]]:
    """
    Keep only evidence sentences that carry at least one [@id].
    Returns (ev_texts, ev_ids_list) with the same length.
    """
    ev_texts, ev_ids = [], []
    for s in sent_snippets or []:
        for m in _CITE_GROUP_RE.finditer(s):
            ids = set(_extract_ids_from_group(m.group(1)))
            if ids:
                ev_texts.append(_norm_ws(s))
                ev_ids.append(ids)
                break
    return ev_texts, ev_ids

class _Similarizer:
    """
    Robust, threshold-free similarity. Prefers SBERT if present;
    else word TF-IDF; else char TF-IDF; else RapidFuzz.
    """
    def __init__(self, corpus: List[str]):
        self.corpus = corpus
        self.backend = None

        if _HAS_ST:
            try:
                self.model = SentenceTransformer("all-MiniLM-L6-v2")
                import numpy as np
                self.enc_corpus = self._st_encode(corpus)
                self.backend = "st"
            except Exception:
                self.backend = None

        if self.backend is None:
            # try word TF-IDF
            try:
                from sklearn.feature_extraction.text import TfidfVectorizer
                from sklearn.preprocessing import normalize
                self.word_vec = TfidfVectorizer(
                    max_df=1.0, min_df=1,
                    ngram_range=(1,2),
                    token_pattern=r"(?u)\b\w+\b"
                )
                X = self.word_vec.fit_transform(corpus)
                self.word_X = normalize(X, norm="l2", copy=False)
                self.backend = "tfidf_word"
            except Exception:
                self.backend = None

        if self.backend is None:
            # try char TF-IDF
            try:
                from sklearn.feature_extraction.text import TfidfVectorizer
                from sklearn.preprocessing import normalize
                self.char_vec = TfidfVectorizer(
                    analyzer="char_wb", ngram_range=(3,5),
                    min_df=1, max_df=1.0
                )
                Xc = self.char_vec.fit_transform(corpus)
                self.char_X = normalize(Xc, norm="l2", copy=False)
                self.backend = "tfidf_char"
            except Exception:
                self.backend = None

        if self.backend is None and not _HAS_RF:
            # last safety: dummy backend (constant similarity)
            self.backend = "constant"

    def _st_encode(self, texts: List[str]):
        import numpy as np
        emb = self.model.encode(texts, convert_to_numpy=True, normalize_embeddings=True)
        return emb.astype("float32")

    def topk(self, query: str, k: int = 5) -> List[Tuple[int, float]]:
        q = _norm_ws(query)
        if not self.corpus:
            return []
        k = max(1, min(k, len(self.corpus)))

        if self.backend == "st":
            import numpy as np
            qv = self._st_encode([q])[0]
            sims = (self.enc_corpus @ qv)
            idx = np.argsort(-sims)[:k]
            return [(int(i), float(sims[i])) for i in idx]

        if self.backend == "tfidf_word":
            from sklearn.metrics.pairwise import cosine_similarity
            qX = self.word_vec.transform([q])
            sims = cosine_similarity(qX, self.word_X).ravel()
            idx = sims.argsort()[::-1][:k]
            return [(int(i), float(sims[i])) for i in idx]

        if self.backend == "tfidf_char":
            from sklearn.metrics.pairwise import cosine_similarity
            qX = self.char_vec.transform([q])
            sims = cosine_similarity(qX, self.char_X).ravel()
            idx = sims.argsort()[::-1][:k]
            return [(int(i), float(sims[i])) for i in idx]

        # RapidFuzz fallback: produce a pseudo-sim score in [0,1]
        if _HAS_RF:
            scored = [(i, partial_ratio(q, c) / 100.0) for i, c in enumerate(self.corpus)]
            scored.sort(key=lambda t: t[1], reverse=True)
            return scored[:k]

        # constant fallback (should not happen in practice)
        return [(i, 0.0) for i in range(k)]

def _reattribute_citations(body_md: str,
                           evidence_snippets: List[str],
                           top_k: int = 5,
                           fallback_keep_all: bool = True) -> str:
    """
    Deterministic, threshold-free re-attribution:
    For each output sentence, keep only IDs found in the top-K nearest evidence sentences.
    No heuristics, no thresholds, no new citations added.
    """
    if not body_md:
        return body_md

    ev_texts, ev_ids_list = _build_evidence(evidence_snippets)
    if not ev_texts:
        # nothing to validate against; return unchanged
        return body_md

    # IDs that appear anywhere in ORIGINAL evidence
    global_supported_ids = set().union(*ev_ids_list) if ev_ids_list else set()
    
    # Build similarizer over evidence only (never LLM outputs)
    sim = _Similarizer(ev_texts)

    # Work sentence by sentence
    sents = split_sentences(body_md)
    if not sents:
        return body_md

    new_sents = []
    for s in sents:
        s0 = s
        groups = list(_CITE_GROUP_RE.finditer(s))
        if not groups:
            new_sents.append(s0)
            continue

        # Compute supported IDs from top-K evidence for THIS sentence
        top = sim.topk(s, k=top_k)
        supported: Set[str] = set()
        for i, _score in top:
            supported |= ev_ids_list[i]

        # Rebuild sentence replacing each [@...] group
        rebuilt = []
        last = 0
        for m in groups:
            rebuilt.append(s[last:m.start()])
            raw_ids = _extract_ids_from_group(m.group(1))
            # Keep only those IDs that are present in supported
            kept = [cid for cid in raw_ids if cid in supported]
            if kept:
                rebuilt.append("[@" + "; @".join(kept) + "]")
            else:
                # NEW: fallback keep-all mode
                if fallback_keep_all:
                    # keep the original IDs that are at least present in the corpus evidence
                    rescue = [cid for cid in raw_ids if cid in global_supported_ids]
                    if rescue:
                        rebuilt.append("[@" + "; @".join(rescue) + "]")
            # else drop the whole group
            last = m.end()
        rebuilt.append(s[last:])
        s_new = _norm_ws("".join(rebuilt))
        s_new = re.sub(r"\s+([,.;:])", r"\1", s_new)
        new_sents.append(s_new)

    out = " ".join(new_sents).strip()
    out = out.replace("[]", "").strip()
    return out

def assemble_markdown_draft(rows: list[dict], max_words: int = 900,
                            synthesize: bool = False, llm_cfg: dict | None = None,
                            fallback_cites: bool = False) -> tuple[str, dict]:
    # collect paragraphs & bibliography (same as before)
    para_pool: list[str] = []
    total_refs: dict[str, dict] = {}
    for r in rows:
        intro_md: str = r.get("intro_md", "")
        bib: dict = r.get("bib", {}) or {}
        for k, v in bib.items():
            total_refs.setdefault(k, v)
        if intro_md:
            para_pool.extend(_split_paragraphs(intro_md))
    if not para_pool:
        return "# Draft Introduction\n\n*(No material found.)*\n", {}

    # bucket paragraphs with the same helper you already have
    buckets: dict[str, list[str]] = {}
    for p in para_pool:
        buckets.setdefault(_bucket_for_para(p), []).append(p)

    # --- LLM branch: abstractive, grounded synthesis ---
    if synthesize:
        # Build compact notes + diverse, citation-rich evidence from buckets
        notes, evidence = _make_planner_notes(buckets, max_words)

        # Prefer citation-bearing snippets and keep variety (shorter first)
        evidence = sorted(evidence, key=lambda s: (_has_cite(s), -len(s)), reverse=True)
        
        # --- NEW: diversity knobs -------------------------------------------
        rng = _rng(llm_cfg)
        rng.shuffle(evidence)  # different order every run (or fixed if seed provided)

        # Randomly drop a small fraction of snippets to change the context
        drop_rate = float((llm_cfg or {}).get("evidence_drop", 0.15))  # 15% by default
        if 0.0 < drop_rate < 0.6:
            evidence = [s for s in evidence if rng.random() > drop_rate]
        # --------------------------------------------------------------------
        

        allowed_ids = sorted(set(re.findall(r"\[@([A-Za-z0-9:_\\-]+)\]", " ".join(evidence))))

        # ---- NEW: context budgeting & packing of evidence ----
        enc_name   = _encoder_name_for((llm_cfg or {}).get("provider","openai"),
                                    (llm_cfg or {}).get("model",""))
        ctx_tokens = _model_ctx_tokens((llm_cfg or {}).get("provider","openai"),
                                    (llm_cfg or {}).get("model",""))

        # SCALE output tokens with desired words (≈1.6 tokens/word), but respect any user cap
        # NEW: floor + larger budget so long outputs are possible
        min_words  = max(int(max_words * 0.90), 600)
        out_tokens = max((llm_cfg or {}).get("max_tokens", 1200), int(max_words * 2.0))
        safety     = 2000  # buffer for instructions/system + JSON/meta

        header_text = f"""
    Write a brand-new INTRODUCTION for a technical paper in civil/structural vision.
    Use ONLY the information contained in the EVIDENCE SNIPPETS. You MUST keep inline
    citations and use ONLY these citation IDs: {", ".join(allowed_ids) if allowed_ids else "(none)"}.
    Do not invent facts or citations. Do not include a “Contributions” section.

    STYLE & FORM:
    - Academic tone, smooth connected prose (2–4 paragraphs), no headings.
    - Natural transitions—no boilerplate like “Background.” or “In this work…”.
    - Integrate citations [@id] where the evidence supports a claim.
    - Target {max_words} words; write no fewer than {min_words} words.

    FOCUS HINTS (derived from many introductions; NOT phrases to copy verbatim):
    {notes}

    EVIDENCE SNIPPETS (verbatim fragments; may include [@id]):
    \"\"\"
    """.strip()

        header_tokens = _count_tokens(header_text, enc_name)
        budget_for_evidence = max(0, ctx_tokens - out_tokens - safety - header_tokens - 10)

        # Pack evidence so we never exceed the context window
        evidence_packed, _ = pack_to_token_budget(evidence,
                                                budget_tokens=budget_for_evidence,
                                                encoder_name=enc_name)

        prompt = (
            header_text
            + "\n"
            + "\n".join(evidence_packed)
            + '\n\"\"\"\n\nNow write the introduction in a single coherent block of Markdown prose (no title).'
        )

        text = _llm_call(prompt,
                 provider=(llm_cfg or {}).get("provider","openai"),
                 model=(llm_cfg or {}).get("model","gpt-4.1-mini"),
                 max_tokens=out_tokens,                         # <— use scaled budget
                 temperature=(llm_cfg or {}).get("temperature", 0.2))

        # Post-normalization & light de-templating
        body = re.sub(r"\s+", " ", (text or "").strip())
        body = re.sub(r"^(Background\.|Overview\.)\s*", "", body, flags=re.I)
        body = re.sub(r"^In this work(,| we)\s*", "", body, flags=re.I)
        if not body.endswith((".", "?", "!")):
            body += "."
            
        # --- NEW: hard-enforce min length with one extend attempt ---
        # If shorter than min_words by > ~50 words, ask the model to extend using the same evidence.
        wc = len(body.split())
        if wc < min_words - 50:
            extend_prompt = (
                "Extend the following introduction to at least "
                f"{min_words} words while keeping the same tone, coherence, and ONLY "
                "using facts supported by the EVIDENCE SNIPPETS provided earlier. "
                "Do NOT add a 'Contributions' section. Keep inline citations [@id] consistent.\n\n"
                "CURRENT INTRODUCTION:\n\"\"\"\n" + body + "\n\"\"\"\n"
            )
            ext = _llm_call(
                extend_prompt,
                provider=(llm_cfg or {}).get("provider","openai"),
                model=(llm_cfg or {}).get("model","gpt-4.1-mini"),
                max_tokens=out_tokens,
                temperature=(llm_cfg or {}).get("temperature", 0.2)
            )
            ext = re.sub(r"\s+", " ", (ext or "").strip())
            if ext:
                body = ext
            if not body.endswith((".", "?", "!")):
                body += "."

        top_k = max(3, min(10, int(max_words / 300)))
        body = _reattribute_citations(body, evidence, top_k=top_k, fallback_keep_all=fallback_cites)

        # Heuristic: insert '.' before new sentence starts if missing
        body = re.sub(r'(?<![.?!])\s+(?=[A-Z])', '. ', body)

        md = ["# Draft Introduction", "", body, ""]
        return "\n".join(md), total_refs


    # 3) pick per bucket with small caps
    # tune per bucket target to keep ~900 words total
    target_words = max_words
    
    # rough allocation (adjust if buckets are small)
    alloc = {
        "background": 0.20, "problem": 0.12, "data": 0.16,
        "method": 0.22, "results": 0.16, "gap": 0.06, "contrib": 0.08
    }
    picks: list[tuple[str, list[str]]] = []
    for b in ["background","problem","data","method","results","gap","contrib"]:
        paras = buckets.get(b, [])
        if not paras:
            continue
        # estimate k by avg 80–120 words per paragraph
        avg_pw = 120  # average words per paragraph
        k = max(1, min(len(paras), round((alloc[b] * target_words) / avg_pw)))
        idx = _mmr_select(paras, k=k, lambda_=0.72)
        chosen = [paras[i] for i in idx]
        # guard: drop paras that start with "This/These/It" (hard coherence)
        chosen = [c for c in chosen if not re.match(r"^(This|These|It)\b", c)]
        if chosen:
            picks.append((b, chosen))

    # 4) stitch with transitions and stop at max_words
    outline_order = ["background","problem","data","method","results","gap","contrib"]
    by_bucket = {b: cs for (b, cs) in picks}
    out_paras: list[str] = []
    wcount = 0
    out_paras, wcount = [], 0
    for b in outline_order:
        for p in by_bucket.get(b, []):
            cand = _smooth(p)   # keep your existing _smooth without lead-ins
            n = len(cand.split())
            if wcount + n > max_words and wcount > 0:
                break
            out_paras.append(cand)
            wcount += n

    # fallbacks if too short: top MMR across remaining
    if wcount < 0.6 * max_words:
        unused = [p for b, ps in buckets.items() for p in ps if p not in out_paras]
        if unused:
            extra_idx = _mmr_select(unused, k=max(1, round((max_words - wcount) / 90)))
            for i in extra_idx:
                cand = _smooth(unused[i])
                n = len(cand.split())
                if wcount + n > max_words: break
                out_paras.append(cand); wcount += n

    body = "\n\n".join(out_paras).strip()
    md = ["# Draft Introduction", "", body, ""]
    return "\n".join(md), total_refs

def assemble_markdown_draft_mapreduce(rows: List[Dict],
                                      max_words: int,
                                      synthesize: bool,
                                      llm_cfg: Dict,
                                      shard_words: int = 2500,
                                      map_words: int = 700,
                                      reduce_words: int = 600,
                                      fallback_cites: bool = False) -> Tuple[str, Dict]:
    """
    Hierarchical pipeline:
      map:   many intros → shards of snippets → (LLM or extractive) shard summaries
      reduce: merge shard summaries → single synopsis (LLM or extractive)
      synthesize: final brand-new introduction (LLM or extractive), no contributions
    """    
    # 1) Collect evidence & bibliography
    total_refs: Dict[str, Dict] = {}
    all_snippets: List[str] = []
    for r in rows:
        intro_md = r.get("intro_md", "")
        bib: dict = r.get("bib", {}) or {}
        for k, v in bib.items():
            total_refs.setdefault(k, v)
        if intro_md:
            all_snippets.extend(_to_snippets(intro_md))
    if not all_snippets:
        return "# Draft Introduction\n\n*(No material found.)*\n", {}

    # 2) Shard
    shards = _shard_by_words(all_snippets, shard_words=shard_words)
    
    # --- NEW: diversity ---
    rng = _rng(llm_cfg)
    rng.shuffle(shards)
    
    # --- NEW: scale per-stage budgets with the requested max_words ---
    num_shards = max(1, len(shards))
    # give ~90% of target across shards in MAP (balanced), but never below your CLI map_words
    map_words_eff = max(map_words, int(max_words * 0.90 / num_shards))
    # let REDUCE carry a large synopsis (≥60% of final target), but never below your CLI reduce_words
    reduce_words_eff = max(reduce_words, int(max_words * 0.60))

    # 3) MAP stage: summarize each shard
    shard_summaries: List[str] = []
    if synthesize:
        for snips in shards:            
            # --- NEW: per-shard randomness (order + small dropout) ----------
            rng.shuffle(snips)
            map_drop = float((llm_cfg or {}).get("map_evidence_drop", 0.10))  # 10% default
            if 0.0 < map_drop < 0.6:
                snips = [s for s in snips if rng.random() > map_drop]
            # -----------------------------------------------------------------
            
            shard_summaries.append(_summarize_with_llm(snips, map_words_eff, llm_cfg, forbid_contrib=True))
    else:
        for snips in shards:            
            rng.shuffle(snips)            
            shard_summaries.append(_extractive_summary(snips, map_words_eff))

    # 4) REDUCE stage: merge shard summaries into a single synopsis
    synopsis_input = _merge_ids_text(*shard_summaries)
    # --- NEW: diversity ---
    rng.shuffle(synopsis_input)
    
    if synthesize:
        enc_name = _encoder_name_for(llm_cfg.get("provider","openai"), llm_cfg.get("model",""))
        ctx_tokens = _model_ctx_tokens(llm_cfg.get("provider","openai"), llm_cfg.get("model",""))
        out_tokens = max(llm_cfg.get("max_tokens", 1200), int(reduce_words_eff * 2.0))
        safety = 2000

        reduce_header = f"""
Write a {reduce_words_eff}-word academic synopsis using ONLY the following EVIDENCE sentences.
Keep inline citations and use ONLY the IDs present. No contributions section, no bullets.

EVIDENCE:
\"\"\" 
""".strip()
        reduce_header_tokens = _count_tokens(reduce_header, enc_name)
        reduce_budget = max(0, ctx_tokens - out_tokens - safety - reduce_header_tokens - 10)

        synopsis_packed, _ = pack_to_token_budget(synopsis_input, budget_tokens=reduce_budget, encoder_name=enc_name)

        synopsis = _summarize_with_llm(synopsis_packed, reduce_words_eff, llm_cfg, forbid_contrib=True)
    else:
        synopsis = _extractive_summary(synopsis_input, reduce_words_eff)


    # 5) SYNTHESIZE stage: produce the final introduction
    if synthesize:
        allowed_ids = sorted(set(re.findall(r"\[@([A-Za-z0-9:_\\-]+)\]", synopsis)))

        enc_name = _encoder_name_for(llm_cfg.get("provider","openai"), llm_cfg.get("model",""))
        ctx_tokens = _model_ctx_tokens(llm_cfg.get("provider","openai"), llm_cfg.get("model",""))

        min_words = max(int(max_words * 0.90), 600)
        out_tokens = max(llm_cfg.get("max_tokens", 1200), int(max_words * 2.0))
        safety = 2000

        final_header = f"""
Write a brand-new INTRODUCTION in 2–4 paragraphs (target {max_words} words; no fewer than {min_words}) using ONLY the facts
in the EVIDENCE below. Keep inline citations and use ONLY these IDs: {", ".join(allowed_ids) if allowed_ids else "(none)"}.
Do not invent facts or citations. Do not include a “Contributions” section. No headings.

EVIDENCE:
\"\"\" 
""".strip()
        final_header_tokens = _count_tokens(final_header, enc_name)
        final_budget = max(0, ctx_tokens - out_tokens - safety - final_header_tokens - 10)

        # --- NEW: build richer final evidence = synopsis sentences + top MMR snippets from originals ---
        syn_lines = split_sentences(synopsis)

        # pick up to ~40 diverse, citation-rich snippets from ALL intros
        # (re-use _mmr_select on the raw all_snippets list)
        # add randomness: pre-shuffle before MMR
        all_snips_shuf = list(all_snippets)
        rng.shuffle(all_snips_shuf)
        top_k = min(40, len(all_snippets))
        extra_idx = _mmr_select(all_snippets, k=top_k, lambda_=0.72)
        extra_snips = [all_snippets[i] for i in extra_idx]

        final_evidence = syn_lines + extra_snips
        
        # also randomly drop a small fraction globally to change final context
        final_drop = float((llm_cfg or {}).get("final_evidence_drop", 0.12))  # 12% default
        if 0.0 < final_drop < 0.6:
            final_evidence = [s for s in final_evidence if rng.random() > final_drop]

        # pack to context budget
        final_packed, _ = pack_to_token_budget(final_evidence, budget_tokens=final_budget, encoder_name=enc_name)

        prompt = final_header + "\n" + "\n".join(final_packed) + '\n\"\"\"\n\nOutput continuous Markdown prose (no title).'

        text = _llm_call(prompt,
                         provider=llm_cfg.get("provider","openai"),
                         model=llm_cfg.get("model","gpt-4.1-mini"),
                         max_tokens=out_tokens,
                         temperature=llm_cfg.get("temperature", 0.2))
        body = re.sub(r"\s+", " ", (text or "").strip())
        
        # --- NEW: enforce min length with a single extend attempt ---
        wc = len(body.split())
        if wc < min_words - 50:
            extend_prompt = (
                "Extend the following introduction to at least "
                f"{min_words} words while keeping the same tone, coherence, and ONLY "
                "using facts supported by the same EVIDENCE provided above. "
                "Do NOT add a 'Contributions' section. Keep inline citations [@id] consistent.\n\n"
                "CURRENT INTRODUCTION:\n\"\"\"\n" + body + "\n\"\"\"\n"
            )
            ext = _llm_call(
                extend_prompt,
                provider=llm_cfg.get("provider","openai"),
                model=llm_cfg.get("model","gpt-4.1-mini"),
                max_tokens=out_tokens,
                temperature=llm_cfg.get("temperature", 0.2)
            )
            ext = re.sub(r"\s+", " ", (ext or "").strip())
            if ext:
                body = ext  
                
        top_k = max(3, min(10, int(max_words / 300)))
        body = _reattribute_citations(body, all_snippets, top_k=top_k, fallback_keep_all=fallback_cites)
        
        # Heuristic: insert '.' before new sentence starts if missing
        body = re.sub(r'(?<![.?!])\s+(?=[A-Z])', '. ', body)
    else:
        # extractive fallback: length-controlled stitching
        body = _extractive_summary(split_sentences(synopsis), max_words)

    if not body.endswith((".", "?", "!")):
        body += "."

    md = ["# Draft Introduction", "", body, ""]
    return "\n".join(md), total_refs

# -------- CLI glue -----------------------------------------------------------

def _load_rows_from_parquet(pq_path: pathlib.Path) -> List[Dict]:
    df = pd.read_parquet(pq_path)
    rows: List[Dict] = []
    # Expect columns: file, title, intro_md, intro_cite_ids, bib_json, error
    for _, r in df.iterrows():
        intro_md = r.get("intro_md") or ""
        bib_json = r.get("bib_json") or "{}"
        try:
            bib = json.loads(bib_json)
        except Exception:
            bib = {}
        rows.append({"intro_md": intro_md, "bib": bib})
    return rows

def _process_one_folder(folder: pathlib.Path, md_draft_name: str, max_words: int, fallback_cites: bool, args) -> tuple[int, int]:
    """Return (num_intros, num_refs_kept) for summary."""
    print(f"{_now()} Starting draft build in {folder.name}")
    t_folder = time.time()   # PATCH: start timer
    
    pq_path = folder / "introductions_full.parquet"
    if not pq_path.exists():
        print(f"{_now()} [skip] {folder.name} – no parquet")
        return (0, 0)

    rows = _load_rows_from_parquet(pq_path)
    ok_rows = [r for r in rows if r.get("intro_md")]
    print(f"{_now()} Loaded {len(ok_rows)} introductions from {pq_path.name}")

    llm_cfg = dict(provider=args.llm_provider, model=args.llm_model,
               max_tokens=args.llm_max_tokens, temperature=args.llm_temperature,
               seed=getattr(args, "seed", None))
    
    if args.mode == "mapreduce":
        draft_md, all_refs = assemble_markdown_draft_mapreduce(
            ok_rows, max_words=args.max_words,
            synthesize=args.synthesize,
            llm_cfg=llm_cfg,
            shard_words=args.shard_words,
            map_words=args.map_words,
            reduce_words=args.reduce_words,
            fallback_cites=fallback_cites
        )
    else:
        # keep your existing assemble_markdown_draft(...) path (single/planner)
        draft_md, all_refs = assemble_markdown_draft(
            ok_rows, max_words=args.max_words,
            synthesize=args.synthesize, llm_cfg=llm_cfg,
            fallback_cites=fallback_cites
        )


    mentioned_ids = set(re.findall(r"\[@([A-Za-z0-9:_\\-]+)\]", draft_md))
    pruned_refs = {k: v for k, v in all_refs.items() if k in mentioned_ids}

    draft_path = folder / md_draft_name
    with open(draft_path, "w", encoding="utf-8") as w:
        w.write(draft_md)
        if pruned_refs:
            w.write("\n\n## References\n\n")
            def sort_key(item):
                k, v = item
                y = v.get("year") or ""
                try:
                    yi = int(re.sub(r"[^0-9]", "", y) or "0")
                except Exception:
                    yi = 0
                first_author = (v.get("authors") or [""])[0]
                return (-yi, first_author.lower(), v.get("title","").lower())
            
            # keep this exact order for both sections
            ordered = sorted(pruned_refs.items(), key=sort_key)

            for cid, meta in ordered:
                w.write(f"[{cid}] {format_bib_entry(meta)}\n")

            # --- NEW: append BibTeX blocks in the same order ---
            w.write("\n")
            for cid, meta in ordered:
                bib = _bibtex_from_meta(
                    cid, meta,
                    bib_source=args.bib_source,
                    mailto=args.mailto
                )
                # user-requested shape:
                # [b54]:
                # <bibtex>
                w.write(f"\n[{cid}]:\n{bib}\n")
    
    dt_folder = time.time() - t_folder   # PATCH: duration
    print(f"{_now()} Wrote draft: {draft_path.name} (refs kept: {len(pruned_refs)})")
    print(f"{_now()} Completed folder {folder.name} (intros={len(ok_rows)}, "
          f"refs={len(pruned_refs)}, duration={dt_folder:.1f}s)")
    return (len(ok_rows), len(pruned_refs))

def int_or_none(value):
    if value.lower() == "none":
        return None
    return int(value)

def main():
    ap = argparse.ArgumentParser(description="Build per-folder draft introductions from parquet results.")
    ap.add_argument("--outdir", required=True, help="Parent directory that contains '<Name> (introductions)' folders.")
    ap.add_argument("--md-draft", default="draft_introduction.md", help="Draft filename to write in each folder.")
    ap.add_argument("--inputs", nargs="*", help="Optional subset of base folder names to process (without '(introductions)').")
    ap.add_argument("--max-words", type=int, default=900, help="Max words for the assembled draft.")
    ap.add_argument("--synthesize", action="store_true", default=False,
                help="Use an LLM to rewrite a coherent, grounded introduction (no contributions).")
    ap.add_argument("--llm-provider", choices=["openai", "anthropic"], default="openai")
    ap.add_argument("--llm-model", default="gpt-4.1-mini")  # set your default
    ap.add_argument("--llm-max-tokens", type=int, default=1200)
    ap.add_argument("--llm-temperature", type=float, default=0.2)
    ap.add_argument("--mode", choices=["single","mapreduce"], default="single",
                help="single = previous planner path; mapreduce = hierarchical map→reduce→synthesize.")
    ap.add_argument("--shard-words", type=int, default=2500,
                    help="Approx. words per shard in the map stage (evidence packing).")
    ap.add_argument("--map-words", type=int, default=700,
                    help="Target words for each shard summary (map stage).")
    ap.add_argument("--reduce-words", type=int, default=600,
                    help="Target words for the merged synopsis (reduce stage).")
    ap.add_argument("--llm-max-concurrency", type=int, default=1,
                    help="Max concurrent LLM calls (keep small to avoid rate limits).")
    ap.add_argument("--runs", type=int, default=1,
                help="How many introductions to generate per folder (1 = current behavior).")
    ap.add_argument("--seed", type=int_or_none, default=None,
                    help="Optional base seed for run-to-run reproducibility; per-run seed = seed + (i-1).")
    ap.add_argument("--fallback-cites", default="False",
                    help="Whether to keep all citations in the fallback summary.")
    ap.add_argument("--bib-source", choices=["local", "web", "local-then-web"], default="web",
                help="Where to obtain BibTeX for the [id]: blocks. "
                     "'local' uses parquet meta only (current). "
                     "'web' queries DOI/Crossref. "
                     "'local-then-web' uses local, falling back to web.")
    ap.add_argument("--mailto", default="[email protected]",
                    help="Contact email sent in Crossref/OpenAlex headers for polite API use.")

    args = ap.parse_args()

    t0 = time.time()
    print(f"{_now()} Starting build_folder_drafts")
    
    base = pathlib.Path(args.outdir).resolve()
    if not base.exists():
        print(f"Outdir not found: {base}", file=sys.stderr)
        sys.exit(2)

    # Find per-folder outputs. If --inputs supplied, restrict to those.
    if args.inputs:
        targets = []
        for name in args.inputs:
            candidates = list(base.glob(f"{name} (introductions)"))
            targets.extend(candidates)
    else:
        targets = [p for p in base.iterdir() if p.is_dir() and p.name.endswith(" (introductions)")]

    if not targets:
        print("No '(introductions)' folders found under outdir.", file=sys.stderr)
        sys.exit(3)
    
    # Fallback citations boolean
    if args.fallback_cites.lower() == 'false':
        args.fallback_cites = False
    else:
        args.fallback_cites = True # Or handle other cases

    # Variable initialization
    total_folders = 0
    total_intros = 0
    total_refs_kept = 0

    for folder in sorted(targets, key=lambda p: p.name.lower()):
        if args.runs <= 1:
            # current behavior
            ni, nr = _process_one_folder(folder, args.md_draft, args.max_words, args.fallback_cites, args)
            total_folders += 1
            total_intros += ni
            total_refs_kept += nr
        else:
            # NEW: numbered drafts per run
            stem = pathlib.Path(args.md_draft).stem
            suffix = pathlib.Path(args.md_draft).suffix or ".md"
            
            if args.seed == "None":
                args.seed = None 
            base_seed = args.seed  # may be None

            for i in range(1, args.runs + 1):
                # per-run seed = seed + (i-1) (only if user provided a base --seed)
                if base_seed is not None:
                    args.seed = base_seed + (i - 1)

                md_name = f"{stem}_{i}{suffix}"
                ni, nr = _process_one_folder(folder, md_name, args.max_words, args.fallback_cites, args)
                total_folders += 1
                total_intros += ni
                total_refs_kept += nr

            # restore original seed value
            args.seed = base_seed

    dt = time.time() - t0
    print(f"{_now()} SUMMARY: folders processed={total_folders}, "
          f"introductions loaded={total_intros}, refs kept={total_refs_kept}, "
          f"duration={dt:.1f}s")
    print(f"{_now()} All folder drafts built. Done.")

if __name__ == "__main__":
    main()