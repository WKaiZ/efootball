from collections import Counter

from jersey_fetch.names import normalize_name
from jersey_fetch.storage import get_manual_override, load_game_data_player_map, load_player_id_map


def row_key(name, position):
    return normalize_name(name), position.strip().upper()


class PlayerIds:
    def __init__(self, conn, country, rows, known=None):
        self.country = country
        self.known = dict(known or {})
        self.by_row = load_game_data_player_map(conn, country)
        self.by_name = load_player_id_map(conn)
        self.row_keys = [row_key(row["name"], row["position"]) for row in rows]
        self.name_counts = Counter(name for name, _position in self.row_keys)

    def find(self, name, position):
        override = get_manual_override(self.country, name, position=position)
        if override:
            return override["player_id"]
        key = row_key(name, position)
        if key in self.known:
            return self.known[key]
        if key in self.by_row:
            return self.by_row[key]
        if self.name_counts[key[0]] > 1:
            return self._only_id_of(key[0])
        return self.by_name.get(key[0])

    def _only_id_of(self, name):
        pids = {self.by_row[key] for key in self.row_keys if key[0] == name and key in self.by_row}
        return pids.pop() if len(pids) == 1 else None

    def remember(self, name, position, pid):
        self.known[row_key(name, position)] = str(pid)

    def waiting(self, name, position):
        return self.known.get(row_key(name, position), "") is None
