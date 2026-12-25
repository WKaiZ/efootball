from dataclasses import dataclass, field
from typing import NamedTuple


@dataclass(eq=False)
class PlayerRole:
    player_id: str
    name: str
    position: str
    rating: float
    recent: bool
    card_type: str
    proficient_positions: set = field(default_factory=set)
    semiproficient_positions: set = field(default_factory=set)


@dataclass(eq=False)
class Assignment:
    slot: str
    player: PlayerRole
    jersey: int


class DraftedSquad(NamedTuple):
    formation: list
    starters: list
    substitutes: list
    wildcards: list
