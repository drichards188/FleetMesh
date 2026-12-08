"""Cost list 2026-12-12 (METRICS.md section 8.6): flying under the small aircraft's visibility limits
is priced, by exposure (a collision with crewed traffic neither saw in time) and as a flight under
the 14 CFR 107.51(c) minimum."""

import pytest

from eval.measure import compute

from .logkit import Log, sample, vehicle

CITY = (37.7900, -122.4200)     # on land, away from every harbour-city hub and drop zone
SEE = {"id": "vis-traffic-strike", "type": "vis_traffic_strike", "per": "flight_hour", "rate": 1.0e-6, "compress": 1.0,
       "draw": False, "when": {"visibility_below_m": 8047.0, "at_m": 4828.0, "floor_m": 4828.0},
       "platforms": ["delivery_drone"]}


def test_flying_under_the_visibility_limits_is_priced_by_exposure_and_each_flight_under_the_minimum(tmp_path):
    lat, lon = CITY

    def run(d, vis, flights):
        # `flights` flights of 20 minutes each, an hour apart; the stand-ins' own integral of the
        # hazard at its real rate rising with the airborne hours (1e-6 an hour under the minimum)
        s, x = [], 0.0
        for t in range(0, 3600 * flights, 10):
            air = t % 3600 < 1200
            x += 1.0e-6 * 10 / 3600 if air and vis <= 4828 else 0.0
            s.append(sample(t, [vehicle(2, lat, lon, alt=60 if air else 3, armed=air, in_air=air, visibility_m=vis,
                                        platform="delivery_drone", hazard_exposure={"vis-traffic-strike": x})]))
        log = Log()
        log.run_event()
        return compute(log.write(d, run={"end_s": 3600.0 * flights, "disruptions": {"hazards": [SEE]}}, truth=s),
                       write=False)["risk"]
    clear, fog = run(tmp_path / "a", 12000.0, 2), run(tmp_path / "b", 3000.0, 2)
    assert clear["visibility"]["exceedances"] == 0 and clear["bottom_line"]["lines_usd"]["regulatory"] == 0.0
    v = fog["visibility"]
    # two flights of 20 minutes under 4,828 m, each past the 360 s grace: two violations at $2,450
    assert v["exceedances"] == 2 and v["each_usd"] == pytest.approx(24500 * 1.0 * 0.1)
    assert fog["bottom_line"]["lines_usd"]["regulatory"] == pytest.approx(-2 * 2450.0)
    (h,) = fog["exposure"]["hazards"]
    # 40 airborne minutes at the reference: 2/3 x 1e-6 expected, the crewed aircraft's people at
    # 0.5 x 2 x VSL each, beside our own fall over the city
    assert h["expected_strikes"] == pytest.approx(2.0 / 3.0 * 1e-6, rel=0.02)
    assert h["expected_crewed_aircraft_usd"] == pytest.approx(2.0 / 3.0 * 1e-6 * 0.5 * 2 * 14.2e6, rel=0.02)
    assert h["expected_third_party_usd"] > h["expected_crewed_aircraft_usd"]
