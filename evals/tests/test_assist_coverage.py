"""Audit the assisted design without opening any participant rows."""

from __future__ import annotations

import json
from itertools import product
from pathlib import Path

import pytest

from evals.assist_coverage import ROOT, First, Item, load_items, main, opportunities, score_bounds


def test_key_and_flags_are_the_ones_used_to_score_in_the_worker() -> None:
    worker = json.loads((ROOT / "worker/src/content.json").read_text(encoding="utf-8"))
    items = load_items()
    assert {i.name: i.gold for i in items} == {i["id"]: i["gold"] for i in worker["part2_items"]}
    assert {i.name: i.flag for i in items} == worker["part2_flags"]


def test_committed_design_cannot_expose_a_right_answer_to_a_prompt() -> None:
    items = load_items()
    assert len(items) == 8
    paths = [path for item in items for path in opportunities(item, "assisted")]
    assert all(not path.asked for path in paths if path.first == First.RIGHT)
    assert all(-1 not in path.changes for path in paths)
    for kind in (First.WRONG, First.UNSURE):
        shown = [path for path in paths if path.first == kind and path.asked]
        assert len(shown) == 6
        assert all(path.changes == {0, 1} for path in shown)


@pytest.mark.parametrize("label,opposite", [("present", "absent"), ("absent", "present")])
def test_wrong_flags_and_abstentions(label: str, opposite: str) -> None:
    item = Item("case", label, opposite)
    paths = {path.first: path for path in opportunities(item, "assisted")}
    # A wrong flag agrees with a definite error. It challenges a right
    # answer, and still disagrees with Can't tell, which scores zero.
    assert paths[First.RIGHT].asked and paths[First.RIGHT].changes == {-1, 0}
    assert not paths[First.WRONG].asked and paths[First.WRONG].changes == {0}
    assert paths[First.UNSURE].asked and paths[First.UNSURE].changes == {0, 1}
    for path in opportunities(item, "unassisted"):
        assert not path.asked and path.changes == {0}


def test_bounds_match_enumerating_all_legal_finals_on_a_small_design() -> None:
    # Independently try all answers on two flagged items and one bare
    # item. No core functions here, so a regression in the production
    # question or scoring rules cannot change this reference.
    items = [
        Item("a", "present", "present"),
        Item("b", "absent", "absent"),
        Item("c", "absent", None),
    ]
    gold = ("yes", "no", "no")
    answers = ("yes", "no", "cant_tell")
    scores: dict[tuple[int, int, int], set[int]] = {}
    for a, b in product(("yes", "no"), repeat=2):
        errors = (a != gold[0]) + (b != gold[1])
        for first in product(answers, repeat=3):
            right = sum(value == label for value, label in zip(first, gold, strict=True))
            key = (right, first.count("cant_tell"), errors)
            choices = [
                answers if flag is not None and value != flag else (value,)
                for value, flag in zip(first, (a, b, None), strict=True)
            ]
            for final in product(*choices):
                points = sum(value == label for value, label in zip(final, gold, strict=True))
                scores.setdefault(key, set()).add(points - right)
    for right in range(4):
        for unsure in range(4 - right):
            expected = {
                errors: (min(values), max(values))
                for (hits, skips, errors), values in scores.items()
                if (hits, skips) == (right, unsure)
            }
            assert score_bounds(items, right, unsure) == expected


def test_every_first_score_and_abstention_count_on_the_committed_design() -> None:
    items = load_items()
    # Losses need a right first answer on a wrong flag. Gains can use
    # the correct flags to fix definite errors, then any remaining flag
    # to resolve Can't tell. No gains or losses on the two bare items.
    for right in range(9):
        for unsure in range(9 - right):
            definite_errors = 8 - right - unsure
            assert score_bounds(items, right, unsure) == {
                k: (-min(right, k), min(6, unsure + min(definite_errors, 6 - k))) for k in range(7)
            }
    assert items == load_items()


@pytest.mark.parametrize("problem", ["duplicate", "missing", "synthetic", "malformed"])
def test_refuses_to_infer_coverage_from_an_invalid_flag_file(tmp_path: Path, problem: str) -> None:
    key = Path("content/part2_items.yaml")
    path = Path("results/assist_flags.json")
    (tmp_path / key.parent).mkdir()
    (tmp_path / path.parent).mkdir()
    (tmp_path / key).write_bytes((ROOT / key).read_bytes())
    flags = json.loads((ROOT / path).read_text(encoding="utf-8"))
    if problem == "duplicate":
        flags["items"].append(flags["items"][0])
    elif problem == "missing":
        flags["items"].pop()
    elif problem == "synthetic":
        flags["synthetic"] = True
    else:
        flags["items"][0]["flag"] = {"points_to": "maybe"}
    (tmp_path / path).write_text(json.dumps(flags), encoding="utf-8")
    with pytest.raises(ValueError):
        load_items(tmp_path)


def test_report_separates_the_design_from_hypothetical_behavior(
    capsys: pytest.CaptureFixture,
) -> None:
    main(["--right", "8", "--unsure", "0"])
    report = capsys.readouterr().out
    committed, scenarios = report.split("Hypothetical score changes")
    assert "correct first answer never triggers a question" in committed
    assert "Can't tell earns no point" in committed
    assert "Start with 8 right" in scenarios
    assert "cannot estimate an effect on people" in scenarios


@pytest.mark.parametrize(
    "args", [["--right", "-1"], ["--unsure", "-1"], ["--right", "7", "--unsure", "2"]]
)
def test_bad_first_answer_counts_are_refused(args: list[str]) -> None:
    with pytest.raises(SystemExit) as error:
        main(args)
    assert error.value.code == 2
