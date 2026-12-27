import pytest

from conftest import Athlete, make_activity, to_model
from runquery import query
from stravalib import model, unit_helper


def activity(**overrides):
    return to_model(model.DetailedActivity, make_activity(**overrides))


@pytest.fixture
def ctx(app):
    # activity_dict uses url_for
    with app.test_request_context():
        yield


@pytest.mark.parametrize("minutes, expected", [
    (5.5, "5:30 /km"),
    (10.0, "10:00 /km"),
    (4 + 59.6 / 60, "5:00 /km"),   # rounding carries into the minutes
    (9.999, "10:00 /km"),
    (0.25, "0:15 /km"),
])
def test_pace_str(minutes, expected):
    assert query._pace_str(minutes, "km") == expected


@pytest.mark.parametrize("seconds, expected", [
    (0, "0:00:00"),
    (59, "0:00:59"),
    (3600 + 5 * 60 + 3, "1:05:03"),
    (110 * 3600 + 15 * 60 + 54, "110:15:54"),
    (1984.7, "0:33:04"),
])
def test_seconds_to_timestr(seconds, expected):
    assert query._seconds_to_timestr(seconds) == expected


def test_run_shows_pace_in_km(ctx):
    # 10 km in 50 min moving, 55 min elapsed
    d = query.activity_dict(Athlete("meters"), activity())
    assert d['distance'] == "10.00 km"
    assert d['speed'] == "5:00 /km"
    assert d['elapsed_speed'] == "5:30 /km"


def test_run_shows_pace_in_miles(ctx):
    d = query.activity_dict(Athlete("feet"), activity())
    assert d['speed'] == "8:03 /mi"
    assert d['elapsed_speed'] == "8:51 /mi"


def test_activity_speed_and_gain_per_distance(ctx):
    # 10 km in 50 min moving, 55 min elapsed, gaining 50 m
    d = query.activity_dict(Athlete("meters"), activity())
    assert d['speed_moving'] == "12.00 km/h"
    assert d['speed_elapsed'] == "10.91 km/h"
    assert d['gain_per_dist'] == "5.0 m/km"
    d = query.activity_dict(Athlete("feet"), activity())
    assert d['speed_moving'] == "7.46 mph"
    assert d['speed_elapsed'] == "6.78 mph"
    assert d['gain_per_dist'] == "26.4 ft/mi"


def test_activity_rates_without_distance_or_time(ctx):
    d = query.activity_dict(Athlete(), activity(type="WeightTraining", distance=0.0, average_speed=0.0))
    assert d['gain_per_dist'] == "-"
    d = query.activity_dict(Athlete(), activity(elapsed_time=0))
    assert d['speed_elapsed'] == "-"


@pytest.mark.parametrize("ride_type", sorted(query.RIDE_TYPES))
def test_ride_types_show_speed(ctx, ride_type):
    d = query.activity_dict(Athlete("meters"), activity(type=ride_type))
    assert d['speed'] == "12.00 km/h"


@pytest.mark.parametrize("pref, activity_type, moving", [
    ("meters", "Ride", "12.00 km/h"),
    ("feet", "Ride", "7.46 mph"),
    ("meters", "Run", "5:00 /km"),
    ("feet", "Run", "8:03 /mi"),
])
def test_zero_elapsed_time(ctx, pref, activity_type, moving):
    d = query.activity_dict(Athlete(pref), activity(type=activity_type, elapsed_time=0))
    assert d['elapsed_speed'] == "-"
    # the moving pace or speed doesn't need the elapsed time
    assert d['speed'] == moving


def test_no_distance(ctx):
    d = query.activity_dict(Athlete(), activity(type="WeightTraining", distance=0.0, average_speed=0.0))
    assert d['has_distance'] is False
    assert d['speed'] == d['elapsed_speed'] == d['gain_per_dist'] == "-"
    assert d['speed_moving'] == "0.00 km/h"
    assert query.activity_dict(Athlete(), activity())['has_distance'] is True


def test_activity_dict_links(ctx):
    d = query.activity_dict(Athlete(), activity(id=77, external_id="garmin_push_555", workout_type=1))
    assert d['link'] == "/activity?id=77"
    assert d['strava_link'] == "https://www.strava.com/activities/77"
    assert d['garmin_link'] == "https://connect.garmin.com/modern/activity/555"
    assert d['workout_type'] == "Race"


def test_activity_without_gps(ctx):
    d = query.activity_dict(Athlete(), activity(start_latlng=None))
    assert d['start_latlng'] is None


# --- search stats ----------------------------------------------------------------

def stats(pref, activities):
    athlete = Athlete(pref)
    return query.stats_localize(athlete, query.calc_stats(athlete, activities))


def test_stats(ctx):
    s = stats("meters", [activity(id=1), activity(id=2)])
    assert s['total'] == {'dist': "20.00 km", 'elevation': "100 m", 'time': "1:50:00"}
    assert s['per_activity']['time'] == "0:55:00"
    assert s['per_dist']['pace'] == "5:30 /km"
    assert s['per_time']['speed'] == "10.91 km/h"


def test_stats_in_miles(ctx):
    s = stats("feet", [activity()])
    assert s['per_dist']['pace'] == "8:51 /mi"
    assert s['per_dist']['elevation'] == "26.4 ft/mi"
    assert s['minimum'] == s['maximum'] == s['per_activity']
    assert s['minimum']['dist'] == s['total']['dist']
    assert s['minimum']['pace'] == "8:51 /mi"
    assert s['minimum']['speed'] == "6.78 mph"
    assert s['minimum']['gain_per_dist'] == "26.4 ft/mi"


def test_stats_zero_distance(ctx):
    s = stats("meters", [activity(type="WeightTraining", distance=0.0, start_latlng=None)])
    assert s['per_dist']['pace'] == "-"
    assert s['per_dist']['elevation'] == "-"
    assert s['per_time']['speed'] == "0.00 km/h"


def test_stats_rates_need_distance_and_time(ctx):
    s = stats("meters", [activity(id=1, distance=0.0), activity(id=2, elapsed_time=0)])
    # the first has no distance for any rate, the second no time for speed
    # and pace
    assert s['maximum']['gain_per_dist'] == "5.0 m/km"
    assert s['maximum_of']['gain_per_dist']['link'] == "/activity?id=2"
    assert 'pace' not in s['maximum_of']
    for group in ("per_activity", "minimum", "maximum"):
        assert s[group]['pace'] == s[group]['speed'] == "-"


def test_stats_zero_distance_and_time(ctx):
    s = stats("meters", [activity(distance=0.0, elapsed_time=0)])
    assert s['per_dist']['pace'] == "-"
    assert s['per_time']['speed'] == "-"


@pytest.mark.parametrize("quantity, digits, expected", [
    (unit_helper.kilometers(7.172), 2, "7.17 km"),
    (unit_helper.meters(43.4), 0, "43 m"),
    (unit_helper.kph(12.0), 2, "12.00 km/h"),
    (unit_helper.miles(6.214), 2, "6.21 mi"),
    (unit_helper.feet(164.0), 0, "164 ft"),
    (unit_helper.mph(17.9), 2, "17.90 mph"),
])
def test_short_units(quantity, digits, expected):
    assert query.short(quantity, digits) == expected
