"""The fitted person (eval/headless/person.py): the archetypes keep their order inside the
published ranges, and a draw is a function of the seed and the item alone."""

from eval.headless.arms import make_arm
from eval.headless.person import Person, load_person


def test_archetypes_keep_their_order():
    p = {a: load_person(a) for a in ("careless", "careful", "careful-follows", "cautious")}
    for kind in ("order", "alert", "pattern", "control"):
        assert p["careless"]["time"][kind] <= p["careful"]["time"][kind] <= p["cautious"]["time"][kind]
    assert p["cautious"]["miss_unflagged"] < p["careful"]["miss_unflagged"] < p["careless"]["miss_unflagged"]
    assert p["careful"]["follow"] < p["careless"]["follow"] < p["careful-follows"]["follow"]
    assert load_person("careful", {"advice.follow.low": 0.3})["follow"] == 0.3


def test_draws_are_the_seeds_and_the_items():
    spec = load_person("careful")
    a, b = Person(spec, 41), Person(spec, 41)
    assert a.duration("order", "x|0") == b.duration("order", "x|0") != Person(spec, 42).duration("order", "x|0")
    n = 4000
    mean = sum(a.duration("order", f"k{i}") for i in range(n)) / n
    assert abs(mean - spec["time"]["order"]) < 0.05 * spec["time"]["order"]
    took = sum(a.defers(f"k{i}") for i in range(n)) / n
    assert abs(took - spec["follow"]) < 0.03
    # an item the officer is silent on goes unnoticed more often, and more so late in the watch
    assert a.p_miss(False, True, 0) > a.p_miss(True, True, 0) == a.p_miss(False, False, 0)
    assert a.p_miss(True, True, 1800) > a.p_miss(True, True, 0)


def test_the_ideal_person_is_the_script_as_it_was():
    ideal, fitted = make_arm("careful"), make_arm("careful", person="fitted")
    assert ideal.person is None and ideal.describe()["person"] == {"person": "ideal"}
    assert fitted.own is fitted.table and any(r.get("follow") for r in fitted.defer["rules"])
    follows = make_arm("careful-follows", person="fitted")
    assert follows.defer is follows.table and not any(r.get("follow") for r in follows.own["rules"])
    assert make_arm("careless", person="fitted").defer["rules"][-1]["name"] == "say-yes"
