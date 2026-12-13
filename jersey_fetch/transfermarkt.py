import asyncio
import os
import re
import sys
import time
import urllib.parse
from contextlib import suppress
from pathlib import Path

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from jersey_fetch.constants import (
    TRANSFERMARKT_PLAYWRIGHT_UA,
    _TRANSFERMARKT_STEALTH_JS,
)
from jersey_fetch.names import nation_labels_equivalent

_transfermarkt_waf_hint_printed = False


def html_looks_like_waf_challenge(html: str) -> bool:
    if not html:
        return False
    h = html.lower()
    if "awswaf.com" in h or "token.awswaf.com" in h:
        return True
    if "human verification" in h and "awswaf" in h:
        return True
    if "awswafintegration" in h.replace(" ", "").lower():
        return True
    return False


def maybe_note_transfermarkt_waf_once(html: str) -> None:
    global _transfermarkt_waf_hint_printed
    if not html_looks_like_waf_challenge(html) or _transfermarkt_waf_hint_printed:
        return
    print(
        f"  {'tm':<10} ! Transfermarkt is showing a bot check (HTML still saved under debug_html/ if needed). "
        "Run with TRANSFERMARKT_INTERACTIVE=1 to complete the check in a saved browser session."
    )
    _transfermarkt_waf_hint_printed = True


def _socks_proxy():
    return os.environ.get("TM_SOCKS_PROXY", "").strip()


def _curl_proxy():
    return {"proxy": f"socks5h://{_socks_proxy()}"} if _socks_proxy() else {}


async def launch_chromium(playwright, *, headless=True, hardened=False):
    launch_args = []
    if hardened:
        launch_args.append("--disable-blink-features=AutomationControlled")
    opts = {"headless": headless}
    if _socks_proxy():
        opts["proxy"] = {"server": f"socks5://{_socks_proxy()}"}
    if launch_args:
        opts["args"] = launch_args
    channel = os.environ.get("PLAYWRIGHT_BROWSER_CHANNEL", "").strip()
    if channel:
        if channel.lower() == "chromium":
            return await playwright.chromium.launch(**opts)
        try:
            return await playwright.chromium.launch(**opts, channel=channel)
        except Exception:
            return await playwright.chromium.launch(**opts)
    if sys.platform == "win32":
        for ch in ("chrome", "msedge"):
            try:
                return await playwright.chromium.launch(**opts, channel=ch)
            except Exception:
                continue
    return await playwright.chromium.launch(**opts)


PROFILE_FALLBACK_SEASON = "26/27"
TMAPI_BASE = "https://tmapi.transfermarkt.technology"
SENIOR_CLUB_TYPE_ID = 1
NATIONAL_CAREER_STATE_RANK = {
    "CURRENT_NATIONAL_PLAYER": 0,
    "RECENT_NATIONAL_PLAYER": 1,
    "FORMER_NATIONAL_PLAYER": 2,
}


def try_transfermarkt_html_curl(url: str, *, require_grid=False):
    try:
        from curl_cffi import requests as curl_requests
    except ImportError:
        return None
    try:
        resp = curl_requests.get(
            url,
            impersonate="chrome",
            **_curl_proxy(),
            timeout=60,
            allow_redirects=True,
            headers={
                "Accept-Language": "de-DE,de;q=0.9,en-US;q=0.8,en;q=0.7",
                "Upgrade-Insecure-Requests": "1",
            },
        )
        if resp.status_code != 200 or not resp.text:
            return None
        if html_looks_like_waf_challenge(resp.text):
            return None
        if require_grid and "grid-view" not in resp.text and "yw2" not in resp.text:
            return None
        return resp.text
    except Exception:
        return None


NAVIGATION_TRIES = 3


async def _past_navigation(page, action):
    for left in reversed(range(NAVIGATION_TRIES)):
        try:
            return await action()
        except PlaywrightTimeoutError:
            raise
        except PlaywrightError:
            if not left or page.is_closed():
                raise
            await page.wait_for_timeout(2000)


async def open_page(page, url, timeout=60000):
    await _past_navigation(page, lambda: page.goto(url, wait_until="domcontentloaded", timeout=timeout))


async def page_html(page):
    return await _past_navigation(page, page.content)


async def fetch_transfermarkt_html_browser(playwright, url: str):
    interactive = os.environ.get("TRANSFERMARKT_INTERACTIVE", "").lower() in {"1", "true", "yes"}
    browser = None
    if interactive:
        profile = Path(os.environ.get(
            "TRANSFERMARKT_PROFILE_DIR", str(Path(__file__).resolve().parent.parent / ".transfermarkt-browser")
        )).expanduser().resolve()
        options = {"headless": False, "locale": "de-DE"}
        channel = os.environ.get("PLAYWRIGHT_BROWSER_CHANNEL", "chrome").strip()
        if channel and channel != "chromium":
            options["channel"] = channel
        context = await playwright.chromium.launch_persistent_context(str(profile), **options)
    else:
        browser = await launch_chromium(playwright, hardened=True)
        context = await browser.new_context(
            user_agent=TRANSFERMARKT_PLAYWRIGHT_UA,
            locale="de-DE",
            timezone_id="Europe/Berlin",
            viewport={"width": 1920, "height": 1080},
        )
    try:
        if not interactive:
            await context.add_init_script(_TRANSFERMARKT_STEALTH_JS)
        page = context.pages[0] if context.pages else await context.new_page()
        await open_page(page, "https://www.transfermarkt.com/")
        await page.wait_for_timeout(800)
        for selector in [
            'button[title*="Accept"]',
            'button:has-text("Accept all")',
            'button:has-text("Alle akzeptieren")',
            'button:has-text("I agree")',
        ]:
            try:
                if await page.is_visible(selector, timeout=1500):
                    await page.click(selector)
                    break
            except Exception:
                pass
        await open_page(page, url, timeout=120000)
        await page.wait_for_timeout(1500)
        html = await page_html(page)
        if interactive and html_looks_like_waf_challenge(html):
            print(f"  {'tm':<10} complete Transfermarkt's human verification in the browser (waiting up to 5 minutes)",
                  flush=True)
            deadline = asyncio.get_running_loop().time() + 300
            while html_looks_like_waf_challenge(html) and asyncio.get_running_loop().time() < deadline:
                await asyncio.sleep(1)
                try:
                    html = await page.content()
                except PlaywrightError:
                    if page.is_closed():
                        raise
                    continue
        elif html_looks_like_waf_challenge(html):
            await page.reload(wait_until="domcontentloaded", timeout=90000)
            await page.wait_for_timeout(2000)
            html = await page_html(page)
        return html
    finally:
        try:
            with suppress(PlaywrightError):
                await context.close()
        finally:
            if browser is not None:
                with suppress(PlaywrightError):
                    await browser.close()


async def fetch_transfermarkt_html(playwright, url: str, *, require_grid=False):
    if os.environ.get("TRANSFERMARKT_INTERACTIVE", "").lower() in {"1", "true", "yes"}:
        return await fetch_transfermarkt_html_browser(playwright, url)
    curl_html = await asyncio.to_thread(try_transfermarkt_html_curl, url, require_grid=require_grid)
    if curl_html:
        return curl_html
    return await fetch_transfermarkt_html_browser(playwright, url)


async def fetch_transfermarkt_rueckennummern_html(playwright, url: str):
    return await fetch_transfermarkt_html(playwright, url, require_grid=True)


TM_MIN_INTERVAL = float(os.environ.get("EFOOTBALL_TM_MIN_INTERVAL", "10"))
TM_LAST = [0.0]
QUICK_URL = "https://www.transfermarkt.com/schnellsuche/ergebnis/schnellsuche?query={q}"
PROFILE_URL = "https://www.transfermarkt.com/-/profil/spieler/{pid}"


class Blocked(Exception):
    pass


async def tm_pace(extra=0.0):
    wait = TM_LAST[0] + TM_MIN_INTERVAL + extra - time.time()
    if wait > 0:
        await asyncio.sleep(wait)
    TM_LAST[0] = time.time()


def tm_pace_sync():
    wait = TM_LAST[0] + TM_MIN_INTERVAL - time.time()
    if wait > 0:
        time.sleep(wait)
    TM_LAST[0] = time.time()


async def fetch_transfermarkt_paced(playwright, url, what):
    await tm_pace()
    try:
        html = await fetch_transfermarkt_html(playwright, url)
    except Exception:
        html = None
    TM_LAST[0] = time.time()
    if html and html_looks_like_waf_challenge(html):
        raise Blocked(f"bot check on {what}")
    return html


async def fetch_quick_search_html(playwright, term):
    url = QUICK_URL.format(q=urllib.parse.quote(term))
    return await fetch_transfermarkt_paced(playwright, url, f"Transfermarkt quick search '{term}'")


YOUTH_OR_OLYMPIC_MARKERS = (
    "u15",
    "u16",
    "u17",
    "u18",
    "u19",
    "u20",
    "u21",
    "u22",
    "u23",
    "olympic",
    "olympics",
    "olympia",
    "olympiad",
)


def try_tmapi_json(url, params=None):
    try:
        from curl_cffi import requests as curl_requests
    except ImportError:
        return None
    try:
        resp = curl_requests.get(
            url,
            impersonate="chrome",
            **_curl_proxy(),
            timeout=60,
            headers={
                "Accept": "application/json",
                "Origin": "https://www.transfermarkt.com",
                "Referer": "https://www.transfermarkt.com/",
            },
            params=params,
        )
        if resp.status_code != 200 or not resp.text:
            return None
        payload = resp.json()
        if not payload.get("success"):
            return None
        return payload.get("data")
    except Exception:
        return None


def fetch_national_career_history(player_id):
    return try_tmapi_json(f"{TMAPI_BASE}/player/{player_id}/national-career-history")


def fetch_clubs_by_ids(club_ids):
    ids = [str(cid) for cid in club_ids if cid]
    if not ids:
        return {}
    data = try_tmapi_json(f"{TMAPI_BASE}/clubs", params=[("ids[]", cid) for cid in ids])
    if not data:
        return {}
    return {str(club.get("id")): club for club in data if club and club.get("id")}


def is_senior_national_club(club):
    if not club:
        return False
    name = club.get("name") or ""
    if is_youth_or_olympic_team(name):
        return False
    club_type = (club.get("baseDetails") or {}).get("clubTypeId")
    if club_type is not None and club_type != SENIOR_CLUB_TYPE_ID:
        return False
    return True


def extract_senior_profile_shirt_number(player_id, expected_nation_label=None):
    history_data = fetch_national_career_history(player_id)
    if not history_data:
        return None
    history = history_data.get("history") or []
    club_ids = history_data.get("clubIds") or [row.get("clubId") for row in history]
    clubs = fetch_clubs_by_ids(club_ids)
    candidates = []
    for row in history:
        try:
            number = int(row.get("shirtNumber") or 0)
        except (TypeError, ValueError):
            continue
        if number <= 0:
            continue
        club = clubs.get(str(row.get("clubId") or ""))
        if not is_senior_national_club(club):
            continue
        club_name = (club or {}).get("name") or ""
        if expected_nation_label and not nation_labels_equivalent(club_name, expected_nation_label):
            continue
        rank = NATIONAL_CAREER_STATE_RANK.get(row.get("careerState"), 99)
        candidates.append((rank, number))
    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0])
    return candidates[0][1]


def shirt_history_grid_present(html):
    if not html:
        return False
    return bool(
        re.search(
            r'<div id="yw2" class="grid-view">',
            html,
            flags=re.IGNORECASE,
        )
    )


def is_youth_or_olympic_team(club_cell):
    club_low = (club_cell or "").strip().lower()
    if re.search(r"\s+b$", club_low):
        return True
    return any(marker in club_low for marker in YOUTH_OR_OLYMPIC_MARKERS)


def extract_national_numbers_from_html(html):
    by_number = {}
    entries = []
    section_match = re.search(
        '<div id="yw2" class="grid-view">(.+?)</table>', html, flags=re.DOTALL | re.IGNORECASE
    )
    if not section_match:
        return (by_number, entries)
    section_html = section_match.group(1)
    for row in re.findall("<tr[^>]*>(.+?)</tr>", section_html, flags=re.DOTALL | re.IGNORECASE):
        cells = re.findall("<td[^>]*>(.*?)</td>", row, flags=re.DOTALL | re.IGNORECASE)
        if len(cells) < 3:
            continue
        season_cell = cells[0]
        if len(cells) >= 4:
            raw_club = cells[2]
            raw_num = cells[3]
        else:
            raw_club = cells[1]
            raw_num = cells[2]
        season = re.sub("<.*?>", "", season_cell).strip()
        club_cell = re.sub("<.*?>", "", raw_club).strip()
        num_cell = re.sub("<.*?>", "", raw_num).strip()
        if not club_cell or not num_cell or (not season):
            continue
        m = re.search(r"\b(\d{1,2})\b", num_cell)
        if not m:
            continue
        num = m.group(1)
        if is_youth_or_olympic_team(club_cell):
            continue
        by_number.setdefault(num, set()).add(club_cell)
        entries.append({"season": season, "country": club_cell, "number": num})
    return (by_number, entries)
