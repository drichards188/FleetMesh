"""measure-17: what lateness costs beyond the contract's terms (customers who give up, goodwill)."""
import pytest

from eval.measure.cost import customer_losses

COSTS = {"customer": {"gives_up_after_s": {"urgent": 1800}, "contact_usd": 8.0},
         "goodwill": {"late_from_s": 600, "share_lost_late": {"low": 0.01, "central": 0.02, "high": 0.04},
                      "share_lost_order": {"low": 0.05, "central": 0.1, "high": 0.2},
                      "orders_per_customer_year": 10.0, "margin_share": 0.5, "not_for": ["medical_emergency"]}}


def o(state, late=None, cls="urgent", earned=0.0, penalty=0.0, kind=None, timeline=None, loaded=None, **kw):
    return {"parcel": "p", "class": cls, "state": state, "offered": state != "carried", "late_s": late, "price": 10.0,
            "earned": earned, "penalty": penalty, "penalty_kind": kind, "miss_usd": 10.0, "timeline": timeline or {},
            "lost_by_cause": kw.get("lost_by_cause", {}), "due_s": 1000.0, "first_loaded_s": loaded}


def test_a_customer_gives_up_and_goodwill_is_priced_by_cause():
    # per $10 order: late 0.02 x 10 x 0.5 x 10 = $1, lost 0.1 x 10 x 0.5 x 10 = $5
    os_ = [
        o("on_time"),
        o("late", 300.0, loaded=900.0),                                       # inside late_from_s: nothing
        o("late", 900.0, loaded=900.0, timeline={"person": 600.0, "vehicle": 300.0}),   # late: $1
        o("late", 2400.0, earned=4.0, loaded=3000.0, timeline={"person": 100.0}),   # gave up: 4 + 10 + 8 + 5
        o("late", 2400.0, earned=4.0, loaded=1500.0),                         # aboard in time: waited for, late $1
        o("open_past_due", 2000.0, kind="missed", penalty=10.0),              # gave up, miss charged already: 8 + 5
        o("failed", lost_by_cause={"vehicle": 8.0}),                          # lost: 8 + 5
        o("failed", cls="medical_emergency"),                                 # a contract class: its contact only
        o("late", 9000.0, cls="standard", loaded=9500.0),                     # no figure for its class: late, $1
        o("carried"),
    ]
    c = customer_losses(os_, COSTS)
    assert c["gave_up"]["count"] == 2 and c["gave_up"]["usd"] == pytest.approx(14.0)
    assert c["contacts"]["count"] == 4 and c["contacts"]["usd"] == pytest.approx(32.0)
    assert c["goodwill"]["late_orders"] == 3 and c["goodwill"]["lost_orders"] == 4
    assert c["goodwill"]["usd"] == pytest.approx(3 * 1.0 + 3 * 5.0)
    assert c["usd"] == pytest.approx(14.0 + 32.0 + 18.0)
    assert c["usd_range"]["high"] == pytest.approx(14.0 + 32.0 + 2 * 18.0)
    assert c["by_cause_usd"]["person"] == pytest.approx(1.0 * 2 / 3 + 27.0, abs=0.01)
    assert sum(c["by_cause_usd"].values()) == pytest.approx(64.0, abs=0.02)


def test_a_cost_list_without_the_figures_prices_nothing():
    c = customer_losses([o("late", 9000.0), o("failed")], {})
    assert c["usd"] is None and c["gave_up"]["count"] == 0 and c["goodwill"]["lost_orders"] == 1
