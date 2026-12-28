#!/usr/bin/env python3
"""Open-source Citation Share verifier and syndication detector for AI search audits.

Solves three systematic distortions in naive AI-visibility analyzers:
1. Citation attribution noise (6-23x inflation): crediting every URL from an AI answer
   to every brand mentioned in that answer without checking the cited page text.
2. Subdomain duplication: counting ru.example.com and example.com as separate sources.
3. Syndication multiplier: treating verbatim reprints of one ranking table across
   multiple news portals as independent endorsements.

Pure Python 3.10+ standard library (zero external dependencies).
License: MIT
"""
from __future__ import annotations

import argparse
import html
import json
import math
import re
import sys
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

SEARCH_UI_ROOTS: frozenset[str] = frozenset({
    "google.com", "google.by", "google.ru", "google.kz", "google.ua",
    "yandex.by", "yandex.ru", "yandex.com", "bing.com", "duckduckgo.com",
})

SECOND_LEVEL_TLDS: frozenset[str] = frozenset({
    "co", "com", "org", "net", "gov", "edu", "ac", "mil", "or", "ne",
})

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (compatible; AICitationVerifier/1.0; +https://github.com/djhjyjd46/ai-citation-verifier)"
)


def clean_host(url: str) -> str:
    """Extract normalized lowercase hostname without www. or port."""
    if not url:
        return ""
    raw = url.strip()
    try:
        parsed = urlparse(raw if "://" in raw else f"https://{raw}")
        host = (parsed.netloc or "").lower().split(":")[0].strip(".")
    except Exception:
        return ""
    return host[4:] if host.startswith("www.") else host


def root_domain(host: str) -> str:
    """Collapse subdomains to root domain (ru.wadline.com -> wadline.com, bbc.co.uk -> bbc.co.uk)."""
    h = (host or "").lower().strip(".")
    if h.startswith("www."):
        h = h[4:]
    parts = [p for p in h.split(".") if p]
    if len(parts) >= 3:
        if parts[-2] in SECOND_LEVEL_TLDS and len(parts[-1]) == 2:
            return ".".join(parts[-3:])
        return ".".join(parts[-2:])
    return h


def strip_html_text(raw_html: str) -> str:
    """Strip scripts, styles, SVGs, and tags into normalized lowercase text."""
    txt = re.sub(r"<(script|style|noscript|svg)[^>]*>.*?</\1>", " ", raw_html, flags=re.S | re.I)
    txt = re.sub(r"<[^>]+>", " ", txt)
    txt = html.unescape(txt)
    return re.sub(r"\s+", " ", txt).strip().lower().replace("ё", "е")


def is_blocked_page(plain_text: str) -> bool:
    """Detect WAF, CAPTCHA, or empty JS shell pages that cannot verify citations."""
    head = plain_text[:1200]
    return (
        len(plain_text) < 500
        or "captcha" in head
        or ("cloudflare" in head and "just a moment" in head)
        or "проверка браузера" in head
        or "ddos-guard" in head
        or ("enable javascript" in head and len(plain_text) < 1200)
    )


def fetch_page_text(url: str, timeout: int = 12, user_agent: str = DEFAULT_USER_AGENT) -> dict[str, Any]:
    """Fetch a cited URL and return stripped lowercase text plus block/status metadata."""
    clean_u = url.split("#")[0].strip()
    req = urllib.request.Request(
        clean_u,
        headers={
            "User-Agent": user_agent,
            "Accept": "text/html,application/xhtml+xml,text/plain;q=0.9,*/*;q=0.8",
            "Accept-Language": "ru-BY,ru;q=0.9,en;q=0.7",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = int(getattr(resp, "status", 200))
            ctype = (resp.headers.get("Content-Type") or "").lower()
            if any(b in ctype for b in ("pdf", "image/", "octet-stream", "video/", "audio/")):
                return {"status": status, "text": "", "blocked": True, "reason": ctype}
            raw = resp.read(700_000)
            charset = "utf-8"
            m_cs = re.search(r"charset=([a-z0-9_\-]+)", ctype)
            if m_cs:
                charset = m_cs.group(1)
            decoded = raw.decode(charset, errors="replace")
            plain = strip_html_text(decoded)
            return {
                "status": status,
                "text": plain[:350_000],
                "blocked": is_blocked_page(plain),
                "len": len(plain),
            }
    except urllib.error.HTTPError as he:
        return {"status": int(he.code), "text": "", "blocked": True, "reason": f"HTTP {he.code}"}
    except Exception as exc:
        return {"status": 0, "text": "", "blocked": True, "reason": str(exc)[:120]}


def url_linked_near_entity(
    answer_text: str,
    target_url: str,
    patterns: list[re.Pattern[str]],
    domains: set[str],
) -> bool:
    """Safe fallback when a cited URL is behind WAF/login: verify the URL sits on the same line as the entity."""
    if not answer_text or not target_url:
        return False
    u_base = target_url.split("#")[0].rstrip("/")
    for line in answer_text.splitlines():
        if u_base in line or target_url in line:
            low = line.lower().replace("ё", "е")
            if any(rg.search(low) for rg in patterns) or any(d in low for d in domains):
                if line.count("http") <= 3 and len(line) <= 650:
                    return True
    return False


def verify_citation_for_entity(
    source_url: str,
    source_title: str,
    answer_text: str,
    patterns: list[re.Pattern[str]],
    own_domains: set[str],
    own_roots: set[str],
    page_cache: dict[str, dict[str, Any]],
) -> tuple[bool, str, str]:
    """Verify whether a single cited source truly references the target entity.

    Returns (is_verified, root_domain_str, method) where method is one of:
    'skipped_own', 'skipped_search_ui', 'url_or_title', 'page_text', 'same_line_fallback', 'unverified'.
    """
    u_clean = (source_url or "").split("#")[0].strip()
    host = clean_host(u_clean)
    rdom = root_domain(host)
    if not rdom or rdom in SEARCH_UI_ROOTS:
        return False, rdom, "skipped_search_ui"
    if rdom in own_roots:
        return False, rdom, "skipped_own"

    ut_low = f"{u_clean} {source_title or ''}".lower().replace("ё", "е")
    if any(rg.search(ut_low) for rg in patterns) or any(d in ut_low for d in own_domains):
        return True, rdom, "url_or_title"

    cached = page_cache.get(u_clean)
    if cached and not cached.get("blocked", True):
        pt = cached.get("text") or ""
        if any(rg.search(pt) for rg in patterns) or any(d in pt for d in own_domains):
            return True, rdom, "page_text"
        return False, rdom, "unverified"

    if url_linked_near_entity(answer_text, source_url, patterns, own_domains):
        return True, rdom, "same_line_fallback"
    return False, rdom, "unverified"


def detect_syndication_clusters(
    domain_to_entities: dict[str, set[str]],
    min_shared_entities: int = 4,
    jaccard_threshold: float = 0.60,
    max_size_ratio: float = 2.0,
) -> list[dict[str, Any]]:
    """Detect groups of distinct root domains repeating nearly identical entity tables (reprint/syndication rings).

    Guards against single-linkage chaining into broad directories by requiring bounded size ratio
    and validating that every reported cluster shares >= min_shared_entities across all its members.
    """
    eligible = {d: ents for d, ents in domain_to_entities.items() if len(ents) >= min_shared_entities}
    domains = sorted(eligible.keys())
    pair_scores: list[tuple[float, int, str, str]] = []

    for i, d1 in enumerate(domains):
        s1 = eligible[d1]
        for d2 in domains[i + 1:]:
            s2 = eligible[d2]
            small, large = (s1, s2) if len(s1) <= len(s2) else (s2, s1)
            if len(large) > len(small) * max_size_ratio:
                continue
            inter = len(s1 & s2)
            if inter < min_shared_entities:
                continue
            union = len(s1 | s2)
            sim = inter / union if union else 0.0
            if sim >= jaccard_threshold:
                pair_scores.append((sim, inter, d1, d2))

    pair_scores.sort(key=lambda x: (-x[0], -x[1], x[2], x[3]))

    # Greedy clique-preserving merge so every member in a cluster stays tightly aligned
    clusters_sets: list[set[str]] = []
    assigned: set[str] = set()
    edge_lookup = {(d1, d2): sim for sim, _, d1, d2 in pair_scores}
    edge_lookup.update({(d2, d1): sim for sim, _, d1, d2 in pair_scores})

    for sim, _, d1, d2 in pair_scores:
        if d1 in assigned and d2 in assigned:
            continue
        if d1 not in assigned and d2 not in assigned:
            clusters_sets.append({d1, d2})
            assigned.add(d1)
            assigned.add(d2)
            continue
        existing, cand = (d1, d2) if d1 in assigned else (d2, d1)
        for cl in clusters_sets:
            if existing in cl:
                cand_shared = set.intersection(*(eligible[x] for x in (cl | {cand})))
                if len(cand_shared) >= min_shared_entities and all((m, cand) in edge_lookup for m in cl):
                    cl.add(cand)
                    assigned.add(cand)
                break

    clusters: list[dict[str, Any]] = []
    for cl in clusters_sets:
        comp = sorted(cl)
        shared = set.intersection(*(eligible[x] for x in comp))
        union_all = set.union(*(eligible[x] for x in comp))
        if len(shared) < min_shared_entities:
            continue
        avg_sim = round(
            sum(edge_lookup[(comp[i], comp[j])] for i in range(len(comp)) for j in range(i + 1, len(comp)))
            / max(len(comp) * (len(comp) - 1) / 2, 1),
            2,
        )
        clusters.append({
            "domains": comp,
            "domain_count": len(comp),
            "avg_jaccard": avg_sim,
            "shared_entities_count": len(shared),
            "shared_entities": sorted(shared),
            "union_entities_count": len(union_all),
        })

    clusters.sort(key=lambda c: (-c["domain_count"], -c["avg_jaccard"], -c["shared_entities_count"]))
    return clusters


def analyze_dataset(
    answers: list[dict[str, Any]],
    entities: list[dict[str, Any]],
    page_cache: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """Run all three scoring methodologies and syndication analysis on a clean answers array."""
    clean_answers = [a for a in answers if not a.get("error") and (a.get("text") or "").strip()]
    engines = sorted({str(a.get("engine") or "unknown") for a in clean_answers})
    n_eng = max(len(engines), 1)

    compiled = [
        (
            ent,
            [re.compile(p, re.I) for p in ent.get("patterns") or [re.escape(ent["name"])]],
            {d.lower().strip() for d in ent.get("domains") or [] if d},
            {root_domain(d) for d in ent.get("domains") or [] if d},
        )
        for ent in entities
    ]

    stats: dict[str, dict[str, Any]] = {}
    domain_to_entities: dict[str, set[str]] = {}
    verification_methods: dict[str, int] = {}

    for ans in clean_answers:
        txt = ans.get("text") or ""
        txt_low = txt.lower().replace("ё", "е")
        eng = str(ans.get("engine") or "unknown")
        sources = ans.get("sources") or []

        for ent, regs, own_doms, own_roots in compiled:
            if not any(rg.search(txt_low) for rg in regs):
                continue
            nm = ent["name"]
            st = stats.setdefault(nm, {
                "name": nm,
                "mentions": 0,
                "engines": set(),
                "naive_hosts": set(),
                "verified_domains": set(),
            })
            st["mentions"] += 1
            st["engines"].add(eng)

            for src in sources:
                raw_u = (src.get("url") or "").strip()
                s_title = (src.get("title") or "").strip()
                host = clean_host(raw_u)
                rdom = root_domain(host)
                if not rdom or rdom in SEARCH_UI_ROOTS or rdom in own_roots:
                    continue
                st["naive_hosts"].add(host)
                if rdom in st["verified_domains"]:
                    continue
                ok, _, method = verify_citation_for_entity(
                    raw_u, s_title, txt, regs, own_doms, own_roots, page_cache
                )
                verification_methods[method] = verification_methods.get(method, 0) + 1
                if ok:
                    st["verified_domains"].add(rdom)
                    domain_to_entities.setdefault(rdom, set()).add(nm)

    leader_mentions = max((v["mentions"] for v in stats.values()), default=1)
    rows: list[dict[str, Any]] = []
    for nm, v in stats.items():
        m = v["mentions"]
        eng_cnt = len(v["engines"])
        naive_cnt = len(v["naive_hosts"])
        ver_cnt = len(v["verified_domains"])

        # Method A: Naive 50/20/30 (uncleaned hosts)
        s_a = round(min(100.0, 50.0 * math.sqrt(m / leader_mentions) + 20.0 * (eng_cnt / n_eng) + 3.0 * min(naive_cnt, 10)), 1)
        # Method B: Pure AI visibility 70/30 (direct answers + engine breadth, zero external syndication bias)
        s_b = round(min(100.0, 70.0 * math.sqrt(m / leader_mentions) + 30.0 * (eng_cnt / n_eng)), 1)
        # Method C: Page-verified external domains 50/20/30
        s_c = round(min(100.0, 50.0 * math.sqrt(m / leader_mentions) + 20.0 * (eng_cnt / n_eng) + 3.0 * min(ver_cnt, 10)), 1)

        inflation = round(naive_cnt / ver_cnt, 1) if ver_cnt > 0 else None
        rows.append({
            "name": nm,
            "mentions": m,
            "share_pct": round((m / len(clean_answers)) * 100.0, 1) if clean_answers else 0.0,
            "engine_count": eng_cnt,
            "naive_domains": naive_cnt,
            "verified_domains": ver_cnt,
            "verified_domain_list": sorted(v["verified_domains"]),
            "inflation_ratio": inflation,
            "score_naive": s_a,
            "score_direct_ai_70_30": s_b,
            "score_verified_ext_50_20_30": s_c,
        })

    rank_a = {r["name"]: i for i, r in enumerate(sorted(rows, key=lambda x: (-x["score_naive"], -x["mentions"], -x["engine_count"], x["name"])), 1)}
    rank_b = {r["name"]: i for i, r in enumerate(sorted(rows, key=lambda x: (-x["score_direct_ai_70_30"], -x["mentions"], -x["engine_count"], -x["verified_domains"], x["name"])), 1)}
    rank_c = {r["name"]: i for i, r in enumerate(sorted(rows, key=lambda x: (-x["score_verified_ext_50_20_30"], -x["mentions"], -x["engine_count"], -x["verified_domains"], x["name"])), 1)}

    for r in rows:
        nm = r["name"]
        r["rank_naive"] = rank_a[nm]
        r["rank_direct_ai_70_30"] = rank_b[nm]
        r["rank_verified_ext_50_20_30"] = rank_c[nm]
        r["delta_b_to_c"] = rank_b[nm] - rank_c[nm]

    rows.sort(key=lambda x: x["rank_direct_ai_70_30"])
    syndication = detect_syndication_clusters(domain_to_entities)

    return {
        "meta": {
            "total_answers": len(clean_answers),
            "engines": engines,
            "engine_count": n_eng,
            "entities_matched": len(rows),
            "verification_methods": verification_methods,
        },
        "syndication_clusters": syndication,
        "entities": rows,
    }


def load_json_source(source: str, timeout: int = 20) -> Any:
    """Load JSON from a local path or HTTP(S) URL."""
    if source.startswith(("http://", "https://")):
        req = urllib.request.Request(source, headers={"User-Agent": DEFAULT_USER_AGENT})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    return json.loads(Path(source).read_text(encoding="utf-8"))


def collect_urls_to_fetch(answers: list[dict[str, Any]], entities: list[dict[str, Any]]) -> list[str]:
    """Collect unique third-party cited URLs excluding search UI domains and all entity own domains."""
    all_own_roots = {root_domain(d) for ent in entities for d in (ent.get("domains") or []) if d}
    urls: set[str] = set()
    for ans in answers:
        if ans.get("error"):
            continue
        for src in ans.get("sources") or []:
            u = (src.get("url") or "").split("#")[0].strip()
            if not u.startswith(("http://", "https://")):
                continue
            rdom = root_domain(clean_host(u))
            if not rdom or rdom in SEARCH_UI_ROOTS or rdom in all_own_roots:
                continue
            urls.add(u)
    return sorted(urls)


def render_markdown_report(result: dict[str, Any], top_n: int = 20) -> str:
    """Render a compact Markdown audit summary."""
    meta = result["meta"]
    lines = [
        "# AI Citation Share Verification Report",
        "",
        f"- Answers analyzed: **{meta['total_answers']}** across **{meta['engine_count']}** engines ({', '.join(meta['engines'])})",
        f"- Entities matched: **{meta['entities_matched']}**",
        f"- Syndication clusters detected: **{len(result['syndication_clusters'])}**",
        "",
        f"## Top-{top_n}: Direct AI (70/30) vs Page-Verified External (50/20/30) vs Naive Attribution",
        "",
        "| Rank (70/30) | Entity | Mentions | Engines | Naive Domains | Verified Domains | Inflation | Rank (50/20/30) | Shift |",
        "| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |",
    ]
    for r in result["entities"][:top_n]:
        inf = f"{r['inflation_ratio']:.1f}x" if r["inflation_ratio"] is not None else "—"
        shift = f"{r['delta_b_to_c']:+d}" if r["delta_b_to_c"] != 0 else "0"
        lines.append(
            f"| {r['rank_direct_ai_70_30']} | {r['name']} | {r['mentions']} | {r['engine_count']}/{meta['engine_count']} "
            f"| {r['naive_domains']} | {r['verified_domains']} | {inf} | {r['rank_verified_ext_50_20_30']} | {shift} |"
        )
    if result["syndication_clusters"]:
        lines.extend(["", "## Detected Syndication / Reprint Clusters", ""])
        for idx, cl in enumerate(result["syndication_clusters"], 1):
            lines.append(
                f"{idx}. **{cl['domain_count']} domains** ({', '.join(cl['domains'])}) — "
                f"**{cl['shared_entities_count']} shared entities**: {', '.join(cl['shared_entities'][:8])}"
            )
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Verify AI-search Citation Share via page-text checks, root-domain collapse, and syndication clustering."
    )
    parser.add_argument("--input", required=True, help="Path or HTTPS URL to raw AI answers JSON (with 'answers' list).")
    parser.add_argument("--entities", required=True, help="Path to entities JSON list ([{name, patterns, domains}]).")
    parser.add_argument("--cache", default="citation_url_cache.json", help="Persistent URL text cache JSON path.")
    parser.add_argument("--no-fetch", action="store_true", help="Do not make live HTTP requests; rely only on --cache.")
    parser.add_argument("--workers", type=int, default=10, help="Concurrent HTTP fetch workers (default: 10).")
    parser.add_argument("--timeout", type=int, default=12, help="Per-URL HTTP timeout in seconds (default: 12).")
    parser.add_argument("--top", type=int, default=20, help="Rows to print in console/Markdown summary (default: 20).")
    parser.add_argument("--output", help="Optional path to save full JSON report.")
    parser.add_argument("--markdown", help="Optional path to save Markdown report.")
    args = parser.parse_args()

    raw_data = load_json_source(args.input)
    answers = raw_data.get("answers") if isinstance(raw_data, dict) else raw_data
    if not isinstance(answers, list):
        raise SystemExit("Input JSON must be a list or an object containing an 'answers' list.")

    entities = json.loads(Path(args.entities).read_text(encoding="utf-8"))
    cache_path = Path(args.cache)
    page_cache: dict[str, dict[str, Any]] = (
        json.loads(cache_path.read_text(encoding="utf-8")) if cache_path.exists() else {}
    )

    urls = collect_urls_to_fetch(answers, entities)
    missing = [u for u in urls if u not in page_cache]
    if missing and not args.no_fetch:
        print(f"Fetching {len(missing)} uncached cited URLs (total unique third-party URLs: {len(urls)})...")
        with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
            futs = {pool.submit(fetch_page_text, u, args.timeout): u for u in missing}
            for fut in as_completed(futs):
                page_cache[futs[fut]] = fut.result()
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(json.dumps(page_cache, ensure_ascii=False), encoding="utf-8")

    readable = sum(1 for u in urls if u in page_cache and not page_cache[u].get("blocked", True))
    print(f"Cited URLs: {len(urls)} total | {readable} readable in cache")

    result = analyze_dataset(answers, entities, page_cache)
    md = render_markdown_report(result, top_n=args.top)
    print("\n" + md)

    if args.output:
        Path(args.output).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"Saved JSON report to {args.output}")
    if args.markdown:
        Path(args.markdown).write_text(md, encoding="utf-8")
        print(f"Saved Markdown report to {args.markdown}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
