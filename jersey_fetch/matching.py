from jersey_fetch.names import normalize_name
from jersey_fetch.text_utils import levenshtein


def _name_token_is_initial_abbrev(tok):
    return len(tok) == 2 and tok[1] == "." and tok[0].isalpha()


SHORT_SURNAME_LENGTH = 7


def _consonants(token):
    out = []
    for ch in token:
        if ch in "aeiouy" or (out and out[-1] == ch):
            continue
        out.append(ch)
    return "".join(out)


def _surname_edits(a, b):
    if min(len(a), len(b)) >= SHORT_SURNAME_LENGTH or _consonants(a) == _consonants(b):
        return 2
    return 1


def _espn_token_equiv(local_tok, espn_tok, surname=False):
    if local_tok == espn_tok:
        return True
    if min(len(local_tok), len(espn_tok)) == 1 and max(len(local_tok), len(espn_tok)) > 1:
        return False
    if _name_token_is_initial_abbrev(espn_tok) and local_tok.startswith(espn_tok[0]) and len(local_tok) > 1:
        return True
    if _name_token_is_initial_abbrev(local_tok) and espn_tok.startswith(local_tok[0]) and len(espn_tok) > 1:
        return True
    short = min(len(local_tok), len(espn_tok))
    long_tok, short_tok = (
        (local_tok, espn_tok) if len(local_tok) >= len(espn_tok) else (espn_tok, local_tok)
    )
    if (
        min(len(local_tok), len(espn_tok)) >= 3
        and short < 4
        and (local_tok.startswith(espn_tok) or espn_tok.startswith(local_tok))
    ):
        return True
    if short >= 3 and long_tok.startswith(short_tok) and short_tok != long_tok:
        return True
    if (
        min(len(local_tok), len(espn_tok)) >= 4
        and levenshtein(local_tok, espn_tok) <= (_surname_edits(local_tok, espn_tok) if surname else 2)
        and local_tok[0] == espn_tok[0]
    ):
        return True
    return False


def _surname_tokens_compatible(local_last, espn_last):
    if local_last == espn_last:
        return True
    if _espn_token_equiv(local_last, espn_last, surname=True):
        return True
    if min(len(local_last), len(espn_last)) >= 4 and levenshtein(local_last, espn_last) <= _surname_edits(local_last, espn_last):
        return True
    return False


def _local_tokens_match_espn_ordered_subsequence(local_tokens, espn_tokens):
    i = 0
    for et in espn_tokens:
        if i >= len(local_tokens):
            break
        if _espn_token_equiv(local_tokens[i], et, surname=i == len(local_tokens) - 1):
            i += 1
    return i == len(local_tokens)


def _two_part_names_compatible_reversed(local_tokens, espn_tokens):
    if len(local_tokens) != 2 or len(espn_tokens) != 2:
        return False
    return (
        _espn_token_equiv(local_tokens[0], espn_tokens[1])
        and _surname_tokens_compatible(local_tokens[1], espn_tokens[0])
    )


def _family_first_compatible_with_given_first(local_tokens, espn_tokens):
    if len(local_tokens) < 2 or len(espn_tokens) < 2:
        return False
    if not _surname_tokens_compatible(local_tokens[0], espn_tokens[-1]):
        return False
    return _local_tokens_match_espn_ordered_subsequence(local_tokens[1:], espn_tokens[:-1])


def compatible_name_tokens(local_name, espn_alias):
    ln = normalize_name(local_name)
    an = normalize_name(espn_alias)
    if not ln or not an:
        return False
    if ln == an:
        return True
    local_tokens = [tok for tok in ln.split() if tok]
    espn_tokens = [tok for tok in an.split() if tok]
    if not local_tokens or not espn_tokens:
        return False
    if len(local_tokens) == 1 and len(espn_tokens) >= 2:
        return local_tokens[0] in espn_tokens
    if len(espn_tokens) == 2 and _name_token_is_initial_abbrev(espn_tokens[0]):
        if len(local_tokens) != 2:
            return False
        if not _surname_tokens_compatible(local_tokens[-1], espn_tokens[-1]):
            return False
        return local_tokens[0][0] == espn_tokens[0][0]
    if len(local_tokens) == 2 and len(espn_tokens) == 2:
        if (
            _surname_tokens_compatible(local_tokens[-1], espn_tokens[-1])
            and _local_tokens_match_espn_ordered_subsequence(local_tokens, espn_tokens)
        ):
            return True
        if _two_part_names_compatible_reversed(local_tokens, espn_tokens):
            return True
        return False
    if len(local_tokens) >= 2 and len(espn_tokens) >= 2:
        if _surname_tokens_compatible(local_tokens[-1], espn_tokens[-1]):
            if _local_tokens_match_espn_ordered_subsequence(local_tokens, espn_tokens):
                return True
        if _family_first_compatible_with_given_first(local_tokens, espn_tokens):
            return True
        if _family_first_compatible_with_given_first(espn_tokens, local_tokens):
            return True
        return False
    return _local_tokens_match_espn_ordered_subsequence(local_tokens, espn_tokens)


def espn_lineup_role(position_abbreviation):
    abbr = (position_abbreviation or "").strip().upper()
    if not abbr or abbr == "SUB":
        return None
    if abbr in {"G", "GK"}:
        return "G"
    if abbr in {"D", "CB", "LB", "RB", "CD-L", "CD-R", "SW", "LWB", "RWB", "WB"}:
        return "D"
    if abbr in {"M", "DM", "CM", "CM-L", "CM-R", "AM", "AM-L", "AM-R", "LM", "RM", "CAM", "CDM"}:
        return "M"
    if abbr in {"F", "FW", "CF", "CF-L", "CF-R", "LW", "RW", "ST", "SS"}:
        return "F"
    return None


def espn_roster_role_compatible(profile_roles, espn_role):
    if not espn_role or not profile_roles:
        return True
    return espn_role in profile_roles


def local_name_is_mononym(key):
    return len([tok for tok in key.split() if tok]) == 1


def espn_skip_mononym_role_mismatch(key, profile_roles, espn_role):
    if not local_name_is_mononym(key):
        return False
    return not espn_roster_role_compatible(profile_roles, espn_role)


def espn_full_given_family_aliases(aliases):
    out = []
    for a in aliases:
        parts = [p for p in a.split() if p]
        if len(parts) < 2:
            continue
        if _name_token_is_initial_abbrev(parts[0]):
            continue
        out.append(a)
    return out


def espn_local_matches_full_aliases(key, aliases):
    fulls = espn_full_given_family_aliases(aliases)
    if not fulls:
        return True
    return any(compatible_name_tokens(key, fa) for fa in fulls)


def espn_local_name_match_score(key, aliases):
    if key in aliases:
        return 100000
    fulls = set(espn_full_given_family_aliases(aliases))
    best = 0
    for a in aliases:
        if not compatible_name_tokens(key, a):
            continue
        score = 1000 + len(a)
        if a in fulls:
            score += 10000
        best = max(best, score)
    return best


def espn_local_name_match_tiebreak(key, aliases):
    fulls = set(espn_full_given_family_aliases(aliases))
    dists = []
    for a in aliases:
        if compatible_name_tokens(key, a):
            swapped = " ".join(reversed(a.split()))
            dists.append((0 if a in fulls else 1, min(levenshtein(key, a), levenshtein(key, swapped))))
    rank, distance = min(dists) if dists else (2, 9999)
    return (-rank, -distance)
