"""Cap the frame collage's species, keeping one slot for a rare visitor.

Kept free of third-party imports so it can be tested without Playwright,
which shoot.py imports at load time.

`species` are the site's recent-API rows (sci, com, n, best_conf, last_seen).
`rarity` maps a scientific name to the number of distinct days the station
heard it in its lookback (fewest = rarest). A name missing from it counts as
0 days when ranking, but never passes `rare_max_days`.
"""
from __future__ import annotations

import zlib


def _num(row: dict, key: str) -> float:
    return row.get(key) or 0


def cap_species(species: list[dict], max_n: int, rarity: dict[str, int],
                min_n: int = 2, min_conf: float = 0.8, keep_top: int | None = None,
                turn: int = 0, rare_max_days: int | None = None
                ) -> tuple[list[dict], dict | None]:
    """Keep the `keep_top` most-heard species, a rare visitor, and let the
    rest of the window take turns in what is left of `max_n`.

    - **Eligible** means at least `min_n` detections in the window or a top
      confidence of at least `min_conf`. BirdNET's one-off calls are
      disproportionately false IDs, so only eligible birds may take the rare
      slot or a turn while eligible ones are waiting.
    - **The rare slot** goes to the eligible bird outside the most-heard that
      was heard on the fewest days. With `rare_max_days` set it must also have
      been heard on no more than that many: a yard regular never takes it, and
      the slot joins the rotation instead. A most-heard bird that is that rare
      is returned as the rare pick, so it can be marked, but takes no slot.
    - **Turns:** `turn` is day * 4 + quarter of the day (shoot.py's
      rotation_turn). Each day the other eligible birds are put in a fresh
      order, and each quarter takes the next slots' worth of them, shifted by
      one whenever the order wraps. So the day's redraws show different birds,
      and none is a rerun of another unless the pool is smaller than the
      slots. Slots nothing eligible can fill go to the next most-heard, so a
      slot is never left empty.

    `keep_top` defaults to `max_n - 1`: the most-heard plus the rare slot,
    with no rotation. Returns (kept, rare_pick) with `kept` in the input
    order; `rare_pick` is None if no bird qualified. With no more species
    than `max_n` the input comes back whole, plus a rare pick only when
    `rare_max_days` is set. `max_n <= 0` turns all of it off.
    """
    if max_n <= 0:
        return species, None

    def eligible(i: int) -> bool:
        return _num(species[i], "n") >= min_n or _num(species[i], "best_conf") >= min_conf

    def rare_enough(i: int) -> bool:
        # With a limit, a bird the rarity data does not mention is unknown,
        # not rare: an unreadable birds.db must not make every bird rare.
        sci = species[i].get("sci")
        return rare_max_days is None or (sci in rarity and rarity[sci] <= rare_max_days)

    def rarest(indices: list[int]) -> int | None:
        cands = [i for i in indices if eligible(i) and rare_enough(i)]
        if not cands:
            return None
        # Stable sorts, least significant key first: later last_seen, then
        # higher confidence, then fewest days heard.
        cands.sort(key=lambda i: species[i].get("last_seen") or "", reverse=True)
        cands.sort(key=lambda i: _num(species[i], "best_conf"), reverse=True)
        cands.sort(key=lambda i: rarity.get(species[i].get("sci"), 0))
        return cands[0]

    # Most heard first; a tie on n goes to the more recently heard.
    by_heard = sorted(range(len(species)), reverse=True,
                      key=lambda i: (_num(species[i], "n"), species[i].get("last_seen") or ""))

    if len(species) <= max_n:
        pick = rarest(by_heard) if rare_max_days is not None else None
        return species, species[pick] if pick is not None else None

    top = max_n - 1 if keep_top is None else max(0, min(keep_top, max_n - 1))
    keep = set(by_heard[:top])
    pick = rarest(by_heard[top:])
    if pick is not None:
        keep.add(pick)
    elif rare_max_days is not None:
        pick = rarest(by_heard[:top])

    slots = max_n - len(keep)
    waiting = [i for i in by_heard if i not in keep]
    day, quarter = divmod(turn, 4)
    good = sorted((i for i in waiting if eligible(i)),
                  key=lambda i: zlib.crc32(f"{day}:{species[i].get('sci') or ''}".encode()))
    if len(good) > slots:
        taken = quarter * slots
        start = (taken + taken // len(good)) % len(good)
        keep.update(good[(start + k) % len(good)] for k in range(slots))
    else:
        keep.update(good)
        keep.update([i for i in waiting if not eligible(i)][:slots - len(good)])

    return [species[i] for i in sorted(keep)], species[pick] if pick is not None else None
