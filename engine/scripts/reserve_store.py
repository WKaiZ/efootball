import cachedb
import cardfetch

STORE = "reserve"
CARD_FIELDS = ("id", "name", "pos", "ovr", "max", "type")


def entry_key(name, position, card_type, rating):
    return f"card|{cardfetch.norm(name)}|{position}|{card_type}|{float(rating):.2f}"


def entry(name, position, card_type, rating):
    return cachedb.get(STORE, entry_key(name, position, card_type, rating)) or {}


def use_card(name, position, card_type, rating, card):
    saved = entry(name, position, card_type, rating).get("card") or {}
    if str(saved.get("id")) == str(card["id"]):
        return False
    card = {field: card.get(field) for field in CARD_FIELDS}
    cachedb.put(STORE, entry_key(name, position, card_type, rating), {"card": {**card, "name": card["name"] or name}})
    return True
