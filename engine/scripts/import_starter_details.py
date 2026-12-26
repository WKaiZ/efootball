import argparse
import json
import re
import struct
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import carddetails
from squad_managers import SQUADS_PATH

FORMATS = {"u8": "B", "u16": "H", "u32": "I", "u64": "Q"}
ABILITY_NAMES = {"setPieceTaking": "set_piece_taking", "ballWinning": "tackling",
                 "gkClearing": "gk_parrying", "jump": "jumping"}
STYLE_NAMES = {"Offensive Full-back": "Offensive Wingback", "The Destroyer": "Destroyer",
               "Box-to-Box": "Box To Box", "Fox in the Box": "Fox In The Box"}


def snake(name):
    return re.sub(r"(?<!^)(?=[A-Z])", "_", name).lower()


def import_details(bundle, starters, cache):
    if bundle[:4] != b"EFCB" or struct.unpack_from("<H", bundle, 4)[0] != 8:
        raise ValueError("Expected a version 8 Winning XI card bundle")
    header_size = struct.unpack_from("<I", bundle, 8)[0]
    header = json.JSONDecoder().raw_decode(bundle[16:16 + header_size].decode())[0]
    count = header["count"]
    columns = {c["name"]: c for c in header["columns"]}

    def read(name, index, width=1):
        c = columns[name]
        fmt = FORMATS[c["type"]]
        return struct.unpack_from(f"<{width}{fmt}", bundle,
                                  c["offset"] + struct.calcsize(fmt) * width * index)

    def value(name, index):
        return read(name, index)[0]

    stats = {key: ABILITY_NAMES.get(key, snake(key)) for key in carddetails.STAT_KEYS}
    indices = [header["abilities"].index(key) for key in stats.values()]
    ability_keys = {name: key for key, name in stats.items()}
    body_indices = [header["appearanceOrder"].index(snake(key)) for key, _ in carddetails.BODY]
    added = 0
    for i in range(count):
        card = str(value("card_id", i))
        if card not in starters or carddetails.has_full_details(cache.get(card)):
            continue

        traits, defense = value("traits", i), value("traits_hi", i)

        def trait(name):
            field = header["traitFields"].get(name)
            offset, bits = field or header["traitFieldsHi"][name]
            return ((traits if field else defense) >> offset) & ((1 << bits) - 1)

        def label(name):
            source = header["traitLabelSource"].get(name, name)
            return header["labels"][source][trait(name)]

        if trait("abilities_blank"):
            continue
        pos = label("position")
        proficiency = value("proficiency", i)
        width = header["proficiencyWidth"]
        prof, semi = [], []
        for j, role in enumerate(header["proficiencyOrder"]):
            familiarity = (proficiency >> (j * width)) & ((1 << width) - 1)
            if role != pos and familiarity in (1, 2):
                (prof if familiarity == 2 else semi).append(role)
        skills = value("skills", i) | (value("skills_hi", i) << 64)
        ai = value("ai_styles", i)
        body = value("appearance", i)
        abilities = read("abilities", i, len(indices))
        boosts = []
        for column in ("booster_id", "booster2_id"):
            boost = header["ownBoosters"][value(column, i)]
            if boost and not boost.get("open"):
                kind = {"special": "conditional", "live_link": "variable",
                        "squad_link": "variable"}.get(boost["type"], "")
                boosts.append([boost["label"], {ability_keys[k]: v for k, v in boost["stats"].items()
                                               if k in ability_keys and v}, kind])
        default_styles = [label(name) for name in ("playing_style", "playing_style_defence")]
        styles = list(dict.fromkeys(STYLE_NAMES.get(style, style) for style in default_styles if style != "---"))
        cache[card] = {
            "name": starters[card], "pos": pos, "prof": prof, "semi": semi,
            "cap": value("level_cap", i) or 1, "stats": [abilities[j] for j in indices],
            "height": value("height_cm", i), "weight": value("weight_kg", i), "age": value("age", i),
            "foot": label("foot").removesuffix(" foot"), "wf": trait("weak_foot_accuracy"),
            "usage": label("weak_foot_usage"), "accuracy": label("weak_foot_accuracy"),
            "form": label("form"), "injury": label("injury_resistance"),
            "styles": cache.get(card, {}).get("styles", styles),
            "phaseStyles": [STYLE_NAMES.get(style, style) if style != "---" else "" for style in default_styles],
            "skills": [skill for j, skill in enumerate(header["skillOrder"]) if skills >> j & 1],
            "ai": [style for j, style in enumerate(header["aiStyleOrder"]) if ai >> j & 1],
            "boosters": boosts, "body": [(body >> (j * 4)) & 15 for j in body_indices],
            "physics": [None] * len(carddetails.PHYSICS), "pack": "", "t": header["snapshot"],
            "bulk": True,
        }
        added += 1
    return added


def main():
    parser = argparse.ArgumentParser(description='Fill missing starter card details from a downloaded Winning XI card bundle.')
    parser.add_argument("bundle", type=Path)
    args = parser.parse_args()
    squads = json.loads(SQUADS_PATH.read_text())
    starters = {card: p["name"] for c in squads["countries"] for p in c["players"]
                if p["section"] == "starters" and (card := carddetails.card_in(p.get("card")))}
    cache = carddetails.load()
    added = import_details(args.bundle.read_bytes(), starters, cache)
    carddetails.save(cache)
    carddetails.publish(carddetails.site_cards(), cache)
    print(f"Imported {added} starter cards; {sum(not carddetails.has_full_details(cache.get(card)) for card in starters)} without stats")


if __name__ == "__main__":
    main()
