"""Which changes of mind could the assisted design ever reveal?

Run `uv run --offline python -m evals.assist_coverage` from the repo root.
This post-study audit reads only the item key and the public flag file.
It never reads a sitting, calls a model, or writes a study result.
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, replace
from enum import StrEnum
from pathlib import Path

import yaml

from core import assist

ROOT = Path(__file__).resolve().parents[1]


class First(StrEnum):
    RIGHT = "Right"
    WRONG = "Wrong Yes or No"
    UNSURE = "Can't tell"


@dataclass(frozen=True)
class Item:
    name: str
    gold: str
    flag: str | None


def load_items(root: Path = ROOT) -> list[Item]:
    """Join the scoring key and flags by item ID, never by position or model answer."""
    key = yaml.safe_load((root / "content/part2_items.yaml").read_text(encoding="utf-8"))
    flags = json.loads((root / "results/assist_flags.json").read_text(encoding="utf-8"))
    if flags.get("real") is not True or flags.get("synthetic") is not False:
        raise ValueError("Expected the committed real flags.")
    if key["checker_model"] != flags["checker_model"]:
        raise ValueError("The item key and flags name different checkers.")

    by_id = {row["item_id"]: row for row in flags["items"]}
    names = [row["id"] for row in key["items"]]
    if not names or len(set(names)) != len(names) or len(by_id) != len(flags["items"]):
        raise ValueError("Expected nonempty, unique item IDs.")
    if set(names) != by_id.keys():
        raise ValueError("The item key and flag file cover different items.")

    items = []
    for row in key["items"]:
        name, gold = row["id"], row["gold"]
        entry = by_id[name]
        if gold not in assist.SIDES or row["feature"] != entry["feature"]:
            raise ValueError(f"Check the label and feature for {name}.")
        side = assist.flag_side(flags, name)
        if entry["flag"] is not None and side is None:
            raise ValueError(f"Unreadable flag for {name}.")
        items.append(Item(name, gold, side))
    if sum(item.flag is not None for item in items) != flags["n_flags"]:
        raise ValueError("The flag count disagrees with the item rows.")
    return items


@dataclass(frozen=True)
class Opportunity:
    first: First
    asked: bool
    changes: frozenset[int]


def opportunities(item: Item, arm: str) -> Iterator[Opportunity]:
    """Try each first answer, then only the choices the person can actually make."""
    gold = {item.name: item.gold}

    def points(answer: str) -> int:
        return assist.score({item.name: answer}, gold)

    for first in assist.ANSWERS:
        before = points(first)
        kind = First.UNSURE if first == "cant_tell" else (First.RIGHT if before else First.WRONG)
        asked = assist.question_needed(arm, item.flag, first)
        if asked:
            rows = [assist.settle(first, asked=True, choice="keep")]
            rows.extend(
                assist.settle(first, asked=True, choice="change", changed_to=answer)
                for answer in assist.ANSWERS
            )
        else:
            rows = [assist.settle(first, asked=False)]
        changes = frozenset(points(row.final_answer) - before for row in rows)
        yield Opportunity(kind, asked, changes)


def score_bounds(items: Sequence[Item], right: int, unsure: int) -> dict[int, tuple[int, int]]:
    """Attainable change in points for each possible count of wrong flags.

    Keep the set of flagged items fixed. Try both directions on every such item
    in memory, all placements of the specified first answers, and every allowed
    choice. Keep reachable totals, without weighting any behavior as more likely.
    """
    if right < 0 or unsure < 0 or right + unsure > len(items):
        raise ValueError("Right and Can't tell counts must fit the number of items.")

    # Key = wrong flags, right first answers, Can't tell first answers so far.
    # The question and available choices depend only on the current item, so
    # prefixes with the same counts can share their set of reachable changes.
    states = {(0, 0, 0): {0}}
    for item in items:
        sides = (None,) if item.flag is None else assist.SIDES
        following: dict[tuple[int, int, int], set[int]] = {}
        for side in sides:
            wrong = side is not None and side != item.gold
            for path in opportunities(replace(item, flag=side), "assisted"):
                for (errors, hits, skips), changes in states.items():
                    new_hits = hits + (path.first == First.RIGHT)
                    new_skips = skips + (path.first == First.UNSURE)
                    if new_hits > right or new_skips > unsure:
                        continue
                    key = (errors + wrong, new_hits, new_skips)
                    following.setdefault(key, set()).update(
                        old + step for old in changes for step in path.changes
                    )
        states = following
    return {
        errors: (min(changes), max(changes))
        for (errors, hits, skips), changes in sorted(states.items())
        if hits == right and skips == unsure
    }


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        description="Audit possible score changes without reading any participant data.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("--right", type=int, default=4, help="hypothetical right first answers")
    parser.add_argument("--unsure", type=int, default=1, help="hypothetical Can't tell answers")
    args = parser.parse_args(argv)
    try:
        items = load_items()
        bounds = score_bounds(items, args.right, args.unsure)
    except ValueError as error:
        parser.error(str(error))

    flagged = [item for item in items if item.flag is not None]
    wrong = sum(item.flag != item.gold for item in flagged)
    print(f"Committed design, {len(items)} items. {len(flagged)} flags, {wrong} against the key.")
    print("Each row counts items where that first answer can prompt a question, gain or lose.")
    print("Arm           First answer       Asked   Can gain   Can lose")
    right_asked = None
    for arm in assist.ARMS:
        paths = [path for item in items for path in opportunities(item, arm)]
        for first in First:
            cases = [path for path in paths if path.first == first]
            asked = sum(case.asked for case in cases)
            gains = sum(1 in case.changes for case in cases)
            losses = sum(-1 in case.changes for case in cases)
            print(f"{arm:<13} {first:<17} {asked:>5} {gains:>10} {losses:>10}")

            if arm == "assisted" and first == First.RIGHT:
                right_asked = asked
    print()
    if right_asked == 0:
        print("With these flags a correct first answer never triggers a question.")
        print("The design cannot show whether a wrong flag could lead someone to give it up.")
    print("People never see the flag direction. They choose whether and how to change.")
    print("Can't tell earns no point and disagrees with either flag direction.")
    print("\nHypothetical score changes, keeping the same flagged items.")
    other = len(items) - args.right - args.unsure
    print(f"Start with {args.right} right, {other} wrong Yes or No, {args.unsure} Can't tell.")
    print("Try every placement of first answers and both directions for each flag.")
    print("Wrong flags   Lowest change   Highest change (points)")
    for errors, (low, high) in bounds.items():
        print(f"{errors:>11} {low:>15} {high:>16}")
    print("These limits compare first and final scores. They cannot estimate an effect on people.")


if __name__ == "__main__":
    main()
