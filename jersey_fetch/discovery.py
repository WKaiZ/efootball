import re
import time
import urllib.parse

import requests
from bs4 import BeautifulSoup

from jersey_fetch.espn import espn_request_json
from jersey_fetch.names import invalid_transfermarkt_title, nation_labels_equivalent, normalize_name
from jersey_fetch.text_utils import levenshtein
from jersey_fetch.transfermarkt import (
    PROFILE_URL,
    TM_LAST,
    Blocked,
    fetch_quick_search_html,
    fetch_transfermarkt_paced,
    html_looks_like_waf_challenge,
    tm_pace,
)

WIKIDATA_UA = "efootball-squad-tool/1.0 (local squad builder; python-requests)"
LOOKUP_ERRORS = []


def _wikidata_get(params):
    for attempt in range(3):
        r = requests.get(
            "https://www.wikidata.org/w/api.php",
            params=params,
            headers={"User-Agent": WIKIDATA_UA},
            timeout=25,
        )
        if r.status_code != 429 or attempt == 2:
            break
        try:
            wait = float(r.headers.get("Retry-After") or 5)
        except ValueError:
            wait = 5
        time.sleep(min(wait, 30) + 1)
    if r.status_code != 200:
        LOOKUP_ERRORS.append(f"Wikidata HTTP {r.status_code}")
    r.raise_for_status()
    return r.json()

ESPN_SEARCH_URL = "https://site.web.api.espn.com/apis/common/v3/search"
ESPN_SEARCH_LIMIT = 100
ESPN_MAX_VARIANTS = 3
ESPN_POSITION_WORDS = {"G": ("goalkeeper", "keeper"), "D": ("back", "defender"), "M": ("midfield",),
                       "F": ("forward", "striker", "winger")}


def espn_player_search(query):
    print(f"  {'search':<10} ESPN '{query}'", flush=True)
    try:
        data = espn_request_json(ESPN_SEARCH_URL, params={"query": query, "type": "player", "limit": ESPN_SEARCH_LIMIT})
    except requests.HTTPError as e:
        LOOKUP_ERRORS.append(f"ESPN search HTTP {getattr(e.response, 'status_code', '?')}")
        return None
    except (requests.RequestException, ValueError) as e:
        LOOKUP_ERRORS.append(f"ESPN search {type(e).__name__}")
        return None
    out = []
    for item in (data or {}).get("items") or []:
        if item.get("type") != "player" or item.get("sport") != "soccer" or not item.get("displayName"):
            continue
        rels = [t.get("core") or {} for t in item.get("teamRelationships") or []]
        link = next((l.get("href") or "" for l in item.get("links") or [] if "/player/_/id/" in (l.get("href") or "")), "")
        out.append({
            "name": item["displayName"],
            "slug": link.rstrip("/").rsplit("/", 1)[-1] if link else "",
            "teams": [t.get("displayName") or "" for t in rels if not t.get("isNational")],
            "national": [t.get("displayName") or "" for t in rels if t.get("isNational")],
            "nation": (item.get("flag") or {}).get("alt") or "",
            "position": (item.get("position") or {}).get("abbreviation") or "",
        })
    return out


def _shares_token(words, name_tokens):
    return any(w in name_tokens or any(len(t) >= 4 and w.startswith(t) for t in name_tokens) for w in words)


def espn_name_variants(results, card_name):
    name_tokens = set(normalize_name(card_name).split())
    out = []
    for r in results or []:
        for raw in (r.get("name"), (r.get("slug") or "").replace("-", " ")):
            v = normalize_name(raw or "")
            if v and v not in out and _shares_token(v.split(), name_tokens):
                out.append(v)
    return out


def _espn_position_fits(abbr, hint):
    words = ESPN_POSITION_WORDS.get((abbr or "").upper()[:1])
    return bool(words) and any(w in normalize_name(hint or "") for w in words)


def espn_hint_filter(results, country_label=None, position_hint=None):
    tests = []
    if country_label:
        tests.append(lambda r: nation_labels_equivalent(r["nation"], country_label)
                     or any(nation_labels_equivalent(n, country_label) for n in r["national"]))
    if position_hint:
        tests.append(lambda r: _espn_position_fits(r["position"], position_hint))
    for test in tests:
        kept = [r for r in results if test(r)]
        if kept:
            results = kept
    return results


def _fuzzy_token_match(token, text, max_dist=2):
    if token in text:
        return True
    if len(token) < 4:
        return False
    for word in text.split():
        if abs(len(word) - len(token)) <= max_dist and levenshtein(token, word) <= max_dist:
            return True
    return False

def score_transfermarkt_candidate(player_name, link, text):
    if not link or "transfermarkt." not in link or "/spieler/" not in link:
        return None
    m = re.search(r"/spieler/(\d+)", link)
    if not m:
        return None
    pid = m.group(1)
    parsed = urllib.parse.urlparse(link)
    path = parsed.path.lower()
    slug = ""
    parts = [p for p in path.split("/") if p]
    if parts:
        slug = parts[0].replace("-", " ")
    player_norm = normalize_name(player_name)
    text_norm = normalize_name(text or "")
    slug_norm = normalize_name(slug)
    player_tokens = [tok for tok in player_norm.split() if tok]
    score = 0
    if slug_norm == player_norm:
        score += 100
    elif player_norm and player_norm in slug_norm:
        score += 80
    if text_norm.startswith(player_norm):
        score += 60
    elif player_norm and player_norm in text_norm:
        score += 40

    exact_matches = 0
    fuzzy_matches = 0
    for tok in player_tokens:
        if tok in slug_norm or tok in text_norm:
            exact_matches += 1
        elif _fuzzy_token_match(tok, slug_norm) or _fuzzy_token_match(tok, text_norm):
            fuzzy_matches += 1
    score += exact_matches * 10 + fuzzy_matches * 6
    if exact_matches + fuzzy_matches == 0:
        return None
    return (score, pid)

def _wikidata_label_match_score(player, label):
    pn = normalize_name(player)
    ln = normalize_name(label or "")
    if not pn or not ln:
        return 0
    if ln == pn:
        return 100
    if pn in ln or ln in pn:
        return 85
    toks = [t for t in pn.split() if t]
    exact_hits = sum(1 for t in toks if t in ln)
    fuzzy_hits = sum(1 for t in toks if t not in ln and _fuzzy_token_match(t, ln))
    total_hits = exact_hits + fuzzy_hits
    if total_hits == 0:
        return 0

    return 45 + exact_hits * 12 + fuzzy_hits * 7

def _wikidata_p2446_transfermarkt_id(claims):
    for c in claims or []:
        try:
            sn = c["mainsnak"]
            if sn.get("snaktype") != "value":
                continue
            dv = sn["datavalue"]["value"]
            if not isinstance(dv, str):
                continue
            url_match = re.search(r"/spieler/(\d+)", dv, flags=re.I)
            if url_match:
                return url_match.group(1)
            if re.fullmatch(r"\d{3,7}", dv.strip()):
                return dv.strip()
        except (KeyError, TypeError, ValueError):
            continue
    return None

async def transfermarkt_id_matches_player(player_name, player_id, playwright=None):
    html = await fetch_transfermarkt_paced(
        playwright, PROFILE_URL.format(pid=player_id), f"Transfermarkt profile page [{player_id}]"
    )
    if not html:
        return False
    title_tag = BeautifulSoup(html, "html.parser").find("title")
    if not title_tag or not title_tag.string:
        return False
    candidate_name = title_tag.string.strip().split(" - ", 1)[0].strip()
    if invalid_transfermarkt_title(candidate_name):
        return False
    player_parts = normalize_name(player_name).split()
    if not player_parts:
        return False
    candidate_norm = normalize_name(candidate_name)
    significant_tokens = [tok for tok in player_parts if len(tok) > 2]
    if not significant_tokens:
        return True
    matched = sum(
        1 for tok in significant_tokens if _fuzzy_token_match(tok, candidate_norm)
    )
    n = len(significant_tokens)
    required = n if n <= 2 else max(2, round(n * 0.75))
    return matched >= required

async def wikidata_transfermarkt_player_id(player, playwright=None):
    try:

        player_norm = normalize_name(player)
        tokens = sorted(
            [t for t in player_norm.split() if len(t) >= 4],
            key=lambda t: -len(t),
        )
        all_queries = [player] + tokens

        all_ids_ordered: list[str] = []
        seen_ids: set[str] = set()

        for query in all_queries:
            hits = _wikidata_get({
                "action": "wbsearchentities",
                "search": query,
                "language": "en",
                "format": "json",
                "limit": 12,
            }).get("search") or []
            for h in hits[:10]:
                eid = h["id"]
                if eid not in seen_ids:
                    seen_ids.add(eid)
                    all_ids_ordered.append(eid)
            if all_ids_ordered and query == player:

                break

        if not all_ids_ordered:
            return None

        entities: dict = {}
        batch_size = 50
        for start in range(0, len(all_ids_ordered), batch_size):
            batch = all_ids_ordered[start : start + batch_size]
            entities.update(_wikidata_get({
                "action": "wbgetentities",
                "ids": "|".join(batch),
                "format": "json",
                "props": "claims|labels",
                "languages": "en",
            }).get("entities") or {})

    except (requests.RequestException, KeyError, ValueError) as e:
        if not LOOKUP_ERRORS:
            LOOKUP_ERRORS.append(f"Wikidata {type(e).__name__}")
        return None

    candidates: list[tuple[int, int, str]] = []
    for rank, eid in enumerate(all_ids_ordered):
        blob = entities.get(eid)
        if not blob:
            continue
        label = (blob.get("labels") or {}).get("en", {}).get("value") or ""
        ls = _wikidata_label_match_score(player, label)
        n_tokens = len(normalize_name(player).split())

        min_ls = 65 if n_tokens >= 2 else 55
        if ls < min_ls:
            continue
        claims = (blob.get("claims") or {}).get("P2446")
        pid = _wikidata_p2446_transfermarkt_id(claims)
        if not pid:
            continue
        candidates.append((ls, -rank, pid))
    candidates.sort(reverse=True)
    perfect = [pid for ls, _rank, pid in candidates if ls == 100]
    if len(perfect) == 1:
        return perfect[0]
    for _ls, _rank, pid in candidates:
        if await transfermarkt_id_matches_player(player, pid, playwright):
            return pid
    return None

async def transfermarkt_http_search_player_id(player, playwright=None):
    html = await fetch_quick_search_html(playwright, player)
    if not html:
        LOOKUP_ERRORS.append("Transfermarkt quick search failed")
        return None
    soup = BeautifulSoup(html, "html.parser")
    scored_hits = []
    seen_pids = set()
    for link in soup.select('a[href*="/spieler/"]'):
        href = link.get("href") or ""
        if not href.startswith("http"):
            href = urllib.parse.urljoin("https://www.transfermarkt.com", href)
        text = link.get_text(" ", strip=True)
        scored = score_transfermarkt_candidate(player, href, text)
        if not scored:
            continue
        score, pid = scored
        if pid in seen_pids:
            continue
        seen_pids.add(pid)
        scored_hits.append((score, pid))
    if not scored_hits:
        return None
    scored_hits.sort(reverse=True)
    unique_pids = {pid for _score, pid in scored_hits}
    best_score, best_pid = scored_hits[0]
    if len(unique_pids) == 1:
        return best_pid
    if best_score >= 100:
        return best_pid
    if await transfermarkt_id_matches_player(player, best_pid, playwright):
        return best_pid
    return None

async def espn_transfermarkt_player_id(player, country_label=None, position_hint=None, searched=None,
                                       playwright=None):
    searched = set() if searched is None else searched
    results = espn_player_search(player)
    if not results:
        return None
    results = espn_hint_filter(results, country_label, position_hint)
    for variant in espn_name_variants(results, player)[:ESPN_MAX_VARIANTS]:
        searched.add(variant)
        pid = await transfermarkt_http_search_player_id(variant, playwright)
        if pid:
            return pid
    return None


async def get_transfermarkt_id(player, page, country_label=None, position_hint=None, espn=True, playwright=None):
    wid = await wikidata_transfermarkt_player_id(player, playwright)
    if wid:
        print(f"  {'id':<10} {player} -> Transfermarkt {wid} (Wikidata)", flush=True)
        return wid

    searched = set()
    if espn:
        espn_hit = await espn_transfermarkt_player_id(player, country_label, position_hint, searched, playwright)
        if espn_hit:
            print(f"  {'id':<10} {player} -> Transfermarkt {espn_hit} (ESPN search + Transfermarkt quick search)", flush=True)
            return espn_hit

    if normalize_name(player) not in searched and len(searched) < ESPN_MAX_VARIANTS:
        tm_http = await transfermarkt_http_search_player_id(player, playwright)
        if tm_http:
            print(f"  {'id':<10} {player} -> Transfermarkt {tm_http} (Transfermarkt HTTP search)", flush=True)
            return tm_http

    name_normalized = normalize_name(player)
    query_parts = [name_normalized]
    if position_hint:
        query_parts.append(normalize_name(position_hint))
    if country_label:
        query_parts.append(normalize_name(country_label))
    search_query = " ".join(part for part in query_parts if part)
    search_url = f"https://www.transfermarkt.com/suche/spieler?query={urllib.parse.quote(search_query)}"
    await tm_pace()
    try:
        await page.goto(search_url)
        await page.wait_for_load_state("domcontentloaded")
        await page.wait_for_timeout(1500)
        if html_looks_like_waf_challenge(await page.content()):
            raise Blocked(f"bot check on Transfermarkt search '{search_query}'")
        links = await page.query_selector_all('a[href*="/spieler/"]')
        for link in links[:15]:
            href = await link.get_attribute("href")
            if not href:
                continue
            m = re.search(r"/spieler/(\d+)", href)
            if m:
                pid = m.group(1)
                print(f"  {'id':<10} {player} -> Transfermarkt {pid} (Transfermarkt search)", flush=True)
                return pid
    except Blocked:
        raise
    except Exception as e:
        LOOKUP_ERRORS.append(f"Transfermarkt search {type(e).__name__}")
        print(f"  {'id':<10} ! Transfermarkt search failed for {player}: {e}", flush=True)
    finally:
        TM_LAST[0] = time.time()
    sources = "Wikidata, ESPN, Transfermarkt" if espn else "Wikidata, Transfermarkt"
    print(f"  {'id':<10} {player}: not found ({sources})", flush=True)
    return None
