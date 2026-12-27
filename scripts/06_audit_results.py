"""Turn hand audit verdicts into error rates, weighted back to group size.

Exposed buildings are wrong when there is no building, or under 10% of the real
building is in the 1% zone. Near misses are wrong when at least 10% of it is.
"Unsure" and blank answers are kept apart: they are not counted as errors, but
the "if unsure are wrong" column shows the most they could add.
"""
import csv
import random
from collections import Counter, defaultdict
from pathlib import Path

AUDIT = Path("data/audit")
DRAWS = 20000


def read(name: str) -> list:
    with open(AUDIT / name, newline="", encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def judge(group: str, verdict: dict) -> str:
    if verdict["building"] == "no":
        # A near miss that isn't a building was rightly left out.
        return "right" if group == "near_miss" else "wrong"
    if verdict["in_zone"] not in ("yes", "no"):
        return "unsure"
    counted = group != "near_miss"
    return "right" if (verdict["in_zone"] == "yes") == counted else "wrong"


def summarize(label: str, groups: list, tally: dict, population: dict) -> None:
    """Print a rate for one or more groups, weighted by group population."""
    rng = random.Random(1)
    total = sum(population[g] for g in groups)
    size = {g: sum(tally[g].values()) for g in groups}

    def rate(*outcomes) -> float:
        return sum(population[g] * sum(tally[g][o] for o in outcomes) / size[g]
                   for g in groups) / total

    # 95% interval: simulate each group's plausible error rate (Jeffreys prior).
    draws = sorted(
        sum(population[g] * rng.betavariate(tally[g]["wrong"] + 0.5,
                                            size[g] - tally[g]["wrong"] + 0.5)
            for g in groups) / total for _ in range(DRAWS))
    low, high = draws[int(DRAWS * 0.025)], draws[int(DRAWS * 0.975)]
    wrong = sum(tally[g]["wrong"] for g in groups)
    unsure = sum(tally[g]["unsure"] for g in groups)
    print(f"{label:<24}{sum(size.values()):>9}{wrong:>7}{unsure:>8}"
          f"{rate('wrong'):>8.1%}  {low:>5.1%} to {high:<6.1%}"
          f"{rate('wrong', 'unsure'):>12.1%}{total * rate('wrong'):>13,.0f}")


def main() -> None:
    sample = {row["id"]: row for row in read("sample.csv")}
    population, tally = {}, defaultdict(Counter)
    for verdict in read("audit_verdicts.csv"):
        row = sample[verdict["id"]]
        population[row["group"]] = int(row["group_population"])
        tally[row["group"]][judge(row["group"], verdict)] += 1

    print(f"{'Group':<24}{'Reviewed':>9}{'Wrong':>7}{'Unsure':>8}{'Rate':>8}"
          f"  {'95% interval':<15}{'If unsure':>12}{'Est. count':>13}\n"
          f"{'':<71}{'are wrong':>12}{'wrong':>13}")
    exposed = sorted(g for g in population if g != "near_miss")
    for group in exposed:
        summarize(group, [group], tally, population)
    summarize("All exposed (weighted)", exposed, tally, population)
    summarize("Near misses left out", ["near_miss"], tally, population)


if __name__ == "__main__":
    main()
