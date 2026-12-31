import argparse
import json
import re
import sys
import threading
from datetime import date
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import carddetails
import cardfetch
import efhub
import reserve_store
import squad_managers
from common import runlock
from common.files import read_json, write_json
from common.nations import RESERVE
from common.paths import CARD_CACHE_PATH, CARD_NAMES_PATH
from efootball_build import card_key

DOCS = ROOT.parent / "docs"
REVIEW = Path(__file__).with_name("card_review.html")
SQUADS = DOCS / "squads.json"
PLAYERS = DOCS / "players.json"
PAGES_PER_TERM = 3
SEARCH_LOCK = threading.Lock()
EFHUB_TYPES = {1: "Standard", 2: "Highlight", 3: "Trending", 4: "Legendary",
               5: "Epic", 6: "Highlight", 7: "BigTime", 8: "Showtime"}
EFHUB_CARD = re.compile(r"(?:https://efhub\.com/players/)?([0-9]+)/?(?:[?#][^\s]*)?")


def search_names(country, name):
    names = [name]
    for (c, key), value in alias_table().items():
        if c == country and key == cardfetch.norm(name):
            names.append(value)
    return list(dict.fromkeys(names))


def alias_table():
    data = read_json(CARD_NAMES_PATH, {})
    return {(c, cardfetch.norm(k)): v for c, names in data.items() if not c.startswith("_")
            for k, v in names.items()}


def efhub_candidates(card_id):
    found = {}
    for player in efhub.card_versions(card_id):
        id = str(player.get("id", ""))
        kind = EFHUB_TYPES.get(player.get("playerType"))
        if not id.isascii() or not id.isdigit() or not kind or not isinstance(player.get("overallRating"), int):
            continue
        img = player.get("imageUrl", "")
        if not isinstance(img, str) or not re.fullmatch(
                rf"https://efimg\.com/efootballhub22/images/player_cards/{id}_(?:l|s)\.png", img):
            img = cardfetch.card_image(id)
        found[id] = {"id": id, "name": player["name"], "pos": player["position"], "type": kind,
                     "ovr": player["overallRating"], "max": player.get("maxOverallRating"),
                     "img": img}
    return found


def pesdb_candidates(names):
    terms = dict.fromkeys(term for name in names for term in cardfetch.search_terms(name))
    tokens = {token for name in names for token in cardfetch.norm(name).split() if len(token) >= 3}
    found = {}
    for term in terms:
        for page in range(1, PAGES_PER_TERM + 1):
            cards, has_next = cardfetch.search(term, None, page)
            for card in cards:
                if tokens & set(cardfetch.norm(card["name"]).split()):
                    id = card["id"]
                    found.setdefault(id, {**card, "img": cardfetch.card_image(id)})
            if not has_next:
                break
    return found


def candidates(country, name, pos, card_type, extra="", current_id=None):
    match = EFHUB_CARD.fullmatch(extra.strip())
    group = cardfetch.card_group(card_type)

    def rank(card):
        return (bool(match and card["id"] != match[1]), card["pos"] != pos,
                cardfetch.card_group(card["type"]) != group, -int(card["id"]))

    with SEARCH_LOCK:
        if match:
            return sorted(efhub_candidates(match[1]).values(), key=rank)
        names = search_names(country, name)
        if not extra and current_id and str(current_id).isdigit():
            try:
                found = efhub_candidates(current_id)
                name_tokens = {t for n in names for t in cardfetch.norm(n).split() if len(t) >= 3}
                if found and any(name_tokens.intersection(cardfetch.norm(c["name"]).split()) for c in found.values()):
                    return sorted(found.values(), key=rank)
            except efhub.EfhubError:
                pass

        found = pesdb_candidates([*names, *([extra] if extra else [])])
        if found:
            preferred = cardfetch.norm(extra or name)
            seed = min(found.values(), key=lambda card: (cardfetch.norm(card["name"]) != preferred, rank(card)))
            try:
                for id, card in efhub_candidates(seed["id"]).items():
                    if card["max"] is None and id in found:
                        card["max"] = found[id]["max"]
                    found[id] = card
            except efhub.EfhubError:
                pass
    return sorted(found.values(), key=rank)


def patch_site(country, name, pos, card_type, rating, url):
    group = cardfetch.card_group(card_type)
    level = int(float(rating)) if group in cardfetch.RATED else None

    def same(p_pos, p_type, p_rating):
        if p_pos != pos or cardfetch.card_group(p_type) != group:
            return False
        return level is None or int(float(p_rating)) == level

    patched = 0
    squads = read_json(SQUADS, None)
    if squads:
        for c in squads["countries"]:
            if c["id"] != country:
                continue
            changed_starter = False
            for p in c["players"]:
                if p["name"] == name and same(p["pos"], p["card_type"], p["rating"]):
                    p["card"] = url
                    patched += 1
                    changed_starter |= p["section"] == "starters"
            if changed_starter:
                details = carddetails.load()
                card_id = carddetails.card_in(url)
                if card_id and not carddetails.has_full_details(details.get(card_id)):
                    details = carddetails.refresh([(card_id, float(rating), card_type)], date.today(), print, 1)
                squad_managers.attach_recommendations([c], details, read_json(squad_managers.CACHE_PATH, {}))
        write_json(SQUADS, squads)
    players = read_json(PLAYERS, None)
    if players:
        for p in players["countries"].get(country, []):
            if p["name"] != name:
                continue
            for row in p["rows"]:
                if same(row[0], row[2], row[1]):
                    row[-2] = url
                    patched += 1
        write_json(PLAYERS, players, compact=True)
    return patched


def likely_cards(selected_key=None):
    cache = read_json(CARD_CACHE_PATH, {})
    cards, misses = cache.get("cards", {}), cache.get("miss", {})
    wanted = {k for k, v in cards.items() if v.get("status") == "likely" or v.get("approx")}
    if selected_key:
        wanted = {selected_key} & cards.keys()
    found = {}

    def offer(country, name, pos, card_type, rating, nation=None):
        key = card_key(country, name, pos, card_type, rating)
        if key in found or (selected_key and key != selected_key):
            return
        if key in misses and key not in cards:
            found[key] = {"key": key, "reason": "missing", "country": country, "nation": nation or country,
                          "name": name, "pos": pos,
                          "type": card_type, "rating": rating, "id": None, "card_type": None,
                          "ovr": None, "max": None, "img": None}
        elif key in wanted:
            entry = cards[key]
            found[key] = {"key": key, "reason": "approximate" if entry.get("approx") else entry.get("status", "confirmed"),
                          "country": country, "nation": nation or country, "name": name, "pos": pos, "type": card_type,
                          "rating": rating, "id": entry["id"], "card_type": entry.get("type"),
                          "ovr": entry.get("ovr"), "max": entry.get("max"),
                          "img": cardfetch.card_image(entry["id"])}

    players = read_json(PLAYERS, {"countries": {}})
    for country, pool in players["countries"].items():
        for p in pool:
            for row in p["rows"]:
                offer(country, p["name"], row[0], row[2], row[1], p.get("nation"))
    squads = read_json(SQUADS, {"countries": []})
    for c in squads["countries"]:
        for p in c["players"]:
            offer(c["id"], p["name"], p["pos"], p["card_type"], p["rating"])
    return sorted(found.values(), key=lambda x: (x["nation"], x["name"], x["pos"]))


def confirm(body):
    key = card_key(body["country"], body["name"], body["pos"], body["type"], body["rating"])
    with runlock.section("card picker"):
        data = read_json(CARD_CACHE_PATH, {})
        entry = data.get("cards", {}).get(key)
        if not entry:
            raise ValueError("no cached card for this row")
        entry["status"] = "confirmed"
        entry.pop("approx", None)
        entry["t"] = date.today().isoformat()
        write_json(CARD_CACHE_PATH, data)
        if body["country"] == RESERVE:
            reserve_store.use_card(body["name"], body["pos"], body["type"], body["rating"],
                                   {"pos": body["pos"], **entry})
    return {"key": key, "id": entry["id"]}


def pick(body):
    country, name, pos = body["country"], body["name"], body["pos"]
    card_type, rating, card = body["type"], body["rating"], body["card"]
    key = card_key(country, name, pos, card_type, rating)
    entry = {"id": str(card["id"]), "type": card["type"], "ovr": card["ovr"], "max": card["max"],
             "status": "confirmed", "t": date.today().isoformat(), "rating": f"{float(rating):.2f}"}
    if cardfetch.card_group(card_type) not in cardfetch.RATED:
        entry["asof"] = date.today().isoformat()
    with runlock.section("card picker"):
        data = read_json(CARD_CACHE_PATH, {})
        cards = data.setdefault("cards", {})
        previous = cards.get(key, {})
        if entry["max"] is None and str(previous.get("id")) == entry["id"]:
            entry["max"] = previous.get("max")
        cards[key] = entry
        data.setdefault("miss", {}).pop(key, None)
        write_json(CARD_CACHE_PATH, data)
        if country == RESERVE:
            reserve_store.use_card(name, pos, card_type, rating, card)
        patched = patch_site(country, name, pos, card_type, rating, cardfetch.card_image(card["id"]))
        if patched and country != RESERVE and SQUADS.exists() and PLAYERS.exists():
            carddetails.publish(carddetails.site_cards(DOCS), carddetails.load(), DOCS)
    return {"key": key, "patched": patched, "img": cardfetch.card_image(card["id"])}


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(DOCS), **kwargs)

    def log_message(self, fmt, *args):
        if self.path.startswith("/api/"):
            sys.stderr.write(f"  {self.command} {self.path} {args[1] if len(args) > 1 else ''}\n")

    def end_headers(self):
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def reply(self, status, payload, ctype="application/json"):
        raw = payload if isinstance(payload, bytes) else json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", f"{ctype}; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/":
            return self.reply(200, REVIEW.read_bytes(), "text/html")
        if path == "/api/likely":
            selected_key = parse_qs(urlparse(self.path).query).get("key", [None])[0]
            return self.reply(200, {"cards": likely_cards(selected_key)})
        return super().do_GET()

    def do_POST(self):
        path = urlparse(self.path).path
        try:
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
            if path == "/api/candidates":
                found = candidates(body["country"], body["name"], body["pos"], body["type"], body.get("search", ""), body.get("id"))
                return self.reply(200, {"cards": found})
            if path == "/api/confirm":
                return self.reply(200, confirm(body))
            if path == "/api/pick":
                return self.reply(200, pick(body))
            return self.reply(404, {"error": "unknown endpoint"})
        except Exception as exc:
            return self.reply(500, {"error": f"{type(exc).__name__}: {exc}"})


def main():
    parser = argparse.ArgumentParser(description="Serve docs/ with a card picker for fixing card images.")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    print(f"  server     http://localhost:{args.port}  (review page; the site itself is at /index.html)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
