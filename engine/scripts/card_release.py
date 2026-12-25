import os
from datetime import date, timedelta

import cachedb
import cardfetch
import efhub
import tmfetch

STORE = "highlight_club"
UNDATED_RETRY_DAYS = int(os.environ.get("EFOOTBALL_UNDATED_RETRY_DAYS") or "14")
FIRST_CARDS = "2021-09-01"
PAPER_RETURN_DAYS = 120
LOAN_RETURN = "RETURNED_FROM_PREVIOUS_LOAN"


class Unknown(Exception):
    pass


def shift(day, days):
    return (date.fromisoformat(day) + timedelta(days=days)).isoformat()


def fresh(day, today, days):
    return bool(day) and shift(day, days) > today


def moves_of(history, main, today):
    out = []
    for item in reversed(((history or {}).get("history") or {}).get("terminated") or []):
        details = item.get("details") or {}
        day = str(details.get("date") or "")[:10]
        if not day or day > today or details.get("isPending"):
            continue
        src, dst = (main(str((item.get(side) or {}).get("clubId") or ""))
                    for side in ("transferSource", "transferDestination"))
        if src != dst:
            out.append({"date": day, "from": src, "to": dst, "type": (item.get("typeDetails") or {}).get("type") or ""})
    return join_stays(in_order(out))


def in_order(moves):
    left, out = sorted(moves, key=lambda move: move["date"]), []
    while left:
        same_day = [move for move in left if move["date"] == left[0]["date"]]
        arrivals = {move["to"] for move in same_day}
        follows = [move for move in same_day if out and move["from"] == out[-1]["to"]]
        starts = [move for move in same_day if move["from"] not in arrivals]
        move = (follows or starts or same_day)[0]
        left.remove(move)
        out.append(move)
    return out


def join_stays(moves):
    out = []
    for move in moves:
        back = out[-1] if out else None
        if (len(out) > 1 and back["type"] == LOAN_RETURN and (back["from"], back["to"]) == (move["to"], move["from"])
                and move["date"] <= shift(back["date"], PAPER_RETURN_DAYS)):
            out.pop()
            out[-1] = {**out[-1], "type": move["type"]}
        else:
            out.append(move)
    return out


def release_club(moves, current, released_by):
    for move in reversed(moves):
        if move["date"] <= FIRST_CARDS or not released_by(shift(move["date"], -1)):
            return move["to"]
    return moves[0]["from"] if moves else current


class Releases:
    def __init__(self, today):
        self.today = today
        self.down = {}
        self.lists = {}
        self.histories = {}

    def ask(self, site, call):
        if site in self.down:
            raise Unknown(self.down[site])
        try:
            try:
                return call()
            except tmfetch.Blocked:
                return call()
        except (tmfetch.Blocked, efhub.Blocked, cardfetch.Unavailable) as e:
            self.down[site] = f"{site} did not answer ({e})"
            raise Unknown(self.down[site]) from e
        except efhub.EfhubError as e:
            raise Unknown(f"{site}: {e}") from e

    def card(self, card_id):
        return cachedb.get(STORE, f"card|{card_id}") or {}

    def save_card(self, card_id, **values):
        cachedb.put(STORE, f"card|{card_id}", {**self.card(card_id), **values})

    def load_clubs(self, ids):
        missing = sorted({i for i in ids if i and i != "0" and not cachedb.get(STORE, f"club|{i}")}, key=int)
        for i in range(0, len(missing), tmfetch.API_BATCH):
            batch = missing[i:i + tmfetch.API_BATCH]
            found = self.ask("Transfermarkt", lambda: tmfetch.api_by_id("clubs", batch))
            for club_id, club in found.items():
                base = club.get("baseDetails") or {}
                main = str(base.get("mainClubId") or "0")
                cachedb.put(STORE, f"club|{club_id}", {"name": club.get("name") or "", "country": base.get("countryId") or 0,
                                                       "main": club_id if main == "0" else main})
        mains = {self.main(i) for i in ids}
        if any(i and not cachedb.get(STORE, f"club|{i}") for i in mains - set(ids)):
            self.load_clubs(mains)

    def club(self, club_id):
        return cachedb.get(STORE, f"club|{club_id}") or {"name": "", "country": 0, "main": club_id}

    def main(self, club_id):
        return self.club(club_id)["main"]

    def moves(self, pid):
        if pid not in self.histories:
            self.histories[pid] = self.fetch_moves(pid)
        return self.histories[pid]

    def fetch_moves(self, pid):
        history = self.ask("Transfermarkt", lambda: tmfetch.api_json(f"/transfer/history/player/{pid}"))
        items = ((history or {}).get("history") or {}).get("terminated") or []
        self.load_clubs({str((item.get(side) or {}).get("clubId") or "")
                         for item in items for side in ("transferSource", "transferDestination")})
        return moves_of(history, self.main, self.today)

    def released_by(self, row, day):
        if row["asof"] and row["asof"] <= day:
            return True
        for by_name in (True, False):
            if self.on_list(row, by_name, since=shift(day, 1)):
                return False
            if self.on_list(row, by_name, as_of=day):
                return True
        self.save_card(row["card"], undated=self.today)
        raise Unknown("release date not found on pesdb")

    def on_list(self, row, by_name, **dates):
        exact = (row["pos"], row["ovr"]) if not by_name or " " not in row["query"] else (None, None)
        key = (row["query"] if by_name else row["country"], *exact, *sorted(dates.items()))
        ids, pages, more = self.lists.get(key, (set(), 0, True))
        while row["card"] not in ids and more and pages < cardfetch.MAX_PAGES:
            pages += 1
            found, more = self.ask("pesdb", lambda: self.card_page(row, by_name, pages, exact, dates))
            ids |= {card["id"] for card in found}
            self.lists[key] = (ids, pages, more)
        return row["card"] in ids

    def card_page(self, row, by_name, page, exact, dates):
        cardfetch._pace(cardfetch.LIST_MIN_INTERVAL)
        if by_name:
            return cardfetch.search(row["query"], exact[0], page, ovr=exact[1], **dates)
        nation, fetched = cardfetch.nation_id(row["country"])
        if fetched:
            cardfetch._pace(cardfetch.LIST_MIN_INTERVAL)
        if not nation:
            return [], False
        return cardfetch.search(None, exact[0], page, nation=nation, ovr=exact[1], **dates)

    def released_club(self, row, moves, current):
        entry = self.card(row["card"])
        if entry.get("released"):
            return entry["released"]
        if fresh(entry.get("undated"), self.today, UNDATED_RETRY_DAYS):
            raise Unknown("release date not found on pesdb")
        club = release_club(moves, current, lambda day: self.released_by(row, day))
        self.save_card(row["card"], released=club)
        return club
