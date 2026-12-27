import datetime as dt
import json
import os
from html.parser import HTMLParser
import re

import pytest

from conftest import run_jobs, make_photo, make_stream, save_cached_activity, make_activity, to_model
from runquery import query
from stravalib import model


# --- search ------------------------------------------------------------------

def search(client, **filters):
    r = client.post("/api/set_search", json=filters)
    assert r.status_code == 200
    result = json.loads(r.data)
    if result['syncing']:
        # as the page does: search again when the activities are fetched
        run_jobs(client.application)
        return search(client, **filters)
    return result


def names(result):
    return sorted(a['name'] for a in result['results'])


@pytest.fixture
def mixed(strava):
    strava.add_activity(id=1, name="Lunch Run", type="Run")
    strava.add_activity(id=2, name="Road Ride", type="Ride")
    strava.add_activity(id=3, name="Zwift Ride", type="VirtualRide")
    strava.add_activity(id=4, name="Commute", type="EBikeRide")
    strava.add_activity(id=5, name="Dog Walk", type="Walk", distance=3000.0)
    strava.add_activity(id=6, name="Gym", type="WeightTraining", distance=0.0, start_latlng=None)


def test_search_requires_login(client):
    assert client.post("/api/set_search", json={}).status_code == 401


def test_search_all(logged_in, mixed):
    assert len(search(logged_in)['results']) == 6


def test_ride_filter_includes_all_ride_types(logged_in, mixed):
    assert names(search(logged_in, type_ride=True)) == ["Commute", "Road Ride", "Zwift Ride"]


def test_type_filters_combine(logged_in, mixed):
    assert names(search(logged_in, type_run=True, type_walk=True)) == ["Dog Walk", "Lunch Run"]


def test_swim_and_kayak_filters(logged_in, strava):
    strava.add_activity(id=1, name="Lake Swim", type="Swim", start_latlng=None)
    strava.add_activity(id=2, name="River Paddle", type="Kayaking")
    strava.add_activity(id=3, name="Lunch Run", type="Run")
    assert names(search(logged_in, type_kayak=True)) == ["River Paddle"]
    assert names(search(logged_in, type_swim=True, type_kayak=True)) == ["Lake Swim", "River Paddle"]



@pytest.fixture
def three_days(strava):
    def add(id, name, local):
        strava.add_activity(id=id, name=name, start_date=local, start_date_local=local)
    add(1, "Monday Run", "2026-12-07T07:00:00Z")
    add(2, "Tuesday Run", "2026-12-08T23:30:00Z")     # late in the day
    add(3, "Wednesday Run", "2026-12-09T00:15:00Z")   # early in the day


def test_date_range_includes_both_days(logged_in, three_days):
    assert names(search(logged_in, date_after="2026-12-08", date_before="2026-12-09")) == [
        "Tuesday Run", "Wednesday Run"]


def test_date_from_and_to_alone(logged_in, three_days):
    assert names(search(logged_in, date_after="2026-12-09")) == ["Wednesday Run"]
    assert names(search(logged_in, date_before="2026-12-07")) == ["Monday Run"]


def test_date_is_the_local_day(logged_in, strava):
    """ the day where the activity was, not in UTC """
    strava.add_activity(id=1, name="Evening Run", start_date="2026-12-09T04:30:00Z",
                        start_date_local="2026-12-08T20:30:00Z")
    assert names(search(logged_in, date_after="2026-12-08", date_before="2026-12-08")) == ["Evening Run"]


def test_invalid_date_is_ignored(logged_in, three_days):
    assert len(search(logged_in, date_after="yesterday")['results']) == 3

def test_search_page_has_a_checkbox_per_type(logged_in):
    html = logged_in.get("/search").data.decode()
    for name, (label, types) in query.TYPE_FILTERS.items():
        assert f'id="type_{name}" data-label="{label}"' in html


def test_title_words(logged_in, mixed):
    assert names(search(logged_in, title_words="ride ROAD")) == ["Road Ride"]


def test_min_distance(logged_in, mixed):
    assert "Dog Walk" not in names(search(logged_in, min_dist="5"))


def test_search_only_zero_distance(logged_in, mixed):
    result = search(logged_in, title_words="gym")
    assert names(result) == ["Gym"]
    assert result['stats'] == {'skipped': 1}


def test_stats_leave_out_zero_distance(logged_in, strava):
    strava.add_activity(id=1, distance=10000.0, total_elevation_gain=50.0,
                        moving_time=3000, elapsed_time=3000)
    strava.add_activity(id=2, distance=0.0, total_elevation_gain=0.0,
                        moving_time=1800, elapsed_time=1800, start_latlng=None)
    result = search(logged_in, type_run=True)
    # both are listed, but the stats are those of the 10 km run alone
    assert len(result['results']) == 2
    stats = result['stats']
    assert stats['skipped'] == 1
    assert stats['total'] == {'dist': "10.00 km", 'elevation': "50 m", 'time': "0:50:00"}
    run = {'dist': "10.00 km", 'elevation': "50 m", 'time': "0:50:00",
           'pace': "5:00 /km", 'speed': "12.00 km/h", 'gain_per_dist': "5.0 m/km"}
    assert stats['per_activity'] == stats['minimum'] == stats['maximum'] == run
    assert stats['per_dist']['pace'] == "5:00 /km"
    assert stats['per_time']['speed'] == "12.00 km/h"


def test_stats_for_matching_activities(logged_in, strava):
    strava.add_activity(id=1, distance=10000.0, total_elevation_gain=50.0, elapsed_time=3300)
    strava.add_activity(id=2, distance=2000.0, total_elevation_gain=100.0, elapsed_time=600)
    strava.add_activity(id=3, type="Ride", distance=30000.0, total_elevation_gain=500.0)
    stats = search(logged_in, type_run=True)['stats']
    assert 'skipped' not in stats
    # The two runs together gain 150 m over 12 km.
    assert stats['per_dist']['elevation'] == "12.5 m/km"
    # 10 km in 55 minutes gaining 50 m, and 2 km in 10 minutes gaining 100 m.
    # Each metric is compared on its own: the fastest is the shorter run.
    assert stats['minimum'] == {'dist': "2.00 km", 'elevation': "50 m", 'time': "0:10:00",
                                'pace': "5:30 /km", 'speed': "10.91 km/h", 'gain_per_dist': "5.0 m/km"}
    assert stats['maximum'] == {'dist': "10.00 km", 'elevation': "100 m", 'time': "0:55:00",
                                'pace': "5:00 /km", 'speed': "12.00 km/h", 'gain_per_dist': "50.0 m/km"}
    # the average of the two runs' own rates, not total over total
    assert stats['per_activity']['pace'] == "5:15 /km"
    assert stats['per_activity']['speed'] == "11.45 km/h"
    assert stats['per_activity']['gain_per_dist'] == "27.5 m/km"


def test_stats_link_the_lowest_and_highest(logged_in, strava):
    strava.add_activity(id=1, name="Long", distance=10000.0, total_elevation_gain=50.0, elapsed_time=3300)
    strava.add_activity(id=2, name="Short", distance=2000.0, total_elevation_gain=100.0, elapsed_time=600)
    stats = search(logged_in)['stats']
    long_run = {'link': "/activity?id=1", 'name': "Long"}
    short_run = {'link': "/activity?id=2", 'name': "Short"}
    assert stats['minimum_of'] == {'dist': short_run, 'elevation': long_run, 'time': short_run,
                                   'pace': long_run, 'speed': long_run, 'gain_per_dist': long_run}
    assert stats['maximum_of'] == {'dist': long_run, 'elevation': short_run, 'time': long_run,
                                   'pace': short_run, 'speed': short_run, 'gain_per_dist': short_run}


def test_search_within_bounds_skips_activities_without_gps(logged_in, mixed):
    bounds = {'_southWest': {'lat': 46.0, 'lng': 7.0}, '_northEast': {'lat': 48.0, 'lng': 9.0}}
    result = search(logged_in, within_bounds=True, mapbounds=bounds)
    assert "Gym" not in names(result)
    assert len(result['results']) == 5


def leaflet_bounds(south, west, north, east):
    return {'_southWest': {'lat': south, 'lng': west}, '_northEast': {'lat': north, 'lng': east}}


@pytest.mark.parametrize("bounds, lat, lng, inside", [
    # an ordinary view
    ((46, 7, 48, 9), 47, 8, True),
    ((46, 7, 48, 9), 47, 10, False),
    ((46, 7, 48, 9), 49, 8, False),
    # crossing the 180° meridian eastward: Leaflet gives east > 180
    ((-20, 170, -10, 190), -15, 179, True),
    ((-20, 170, -10, 190), -15, -179, True),
    ((-20, 170, -10, 190), -15, 160, False),
    ((-20, 170, -10, 190), -15, -160, False),
    # crossing it westward: west < -180
    ((-20, -190, -10, -170), -15, 175, True),
    ((-20, -190, -10, -170), -15, -175, True),
    ((-20, -190, -10, -170), -15, 0, False),
    # a view of the map scrolled a full turn away
    ((46, 367, 48, 369), 47, 8, True),
    # the whole world, and more than one copy of it
    ((-90, -180, 90, 180), 47, 8, True),
    ((-90, -180, 90, 180), 47, 180, True),
    ((-85, -400, 85, 400), 47, -179, True),
    # latitudes at and past the poles
    ((80, 0, 90, 20), 89.5, 10, True),
    ((-95, 0, -80, 20), -89.5, 10, True),
])
def test_in_map_area(bounds, lat, lng, inside):
    area = query.map_area(leaflet_bounds(*bounds))
    assert query.in_map_area(area, lat, lng) is inside


def test_search_within_bounds_across_the_180_meridian(logged_in, strava):
    strava.add_activity(id=1, name="Fiji", start_latlng=[-17.8, 178.4])
    strava.add_activity(id=2, name="Samoa", start_latlng=[-13.8, -171.8])
    strava.add_activity(id=3, name="Zurich", start_latlng=[47.4, 8.5])
    bounds = leaflet_bounds(-25, 170, -5, 190)
    assert names(search(logged_in, within_bounds=True, mapbounds=bounds)) == ["Fiji", "Samoa"]


def test_search_no_match_has_empty_stats(logged_in, mixed):
    result = search(logged_in, title_words="nothing-matches")
    assert result == {'results': [], 'stats': {}, 'syncing': False}


# --- photo locations ---------------------------------------------------------------

START = dt.datetime(2026, 1, 2, 8, 0, tzinfo=dt.timezone.utc)


class Obj:
    def __init__(self, **kw):
        self.__dict__.update(kw)


def streams_with(time_data, latlng_data):
    return {'time': Obj(data=time_data), 'latlng': Obj(data=latlng_data)}


def photo_at(seconds):
    return Obj(created_at=START + dt.timedelta(seconds=seconds))


@pytest.mark.parametrize("streams", [
    None,
    {},
    {'time': Obj(data=[0, 100])},
    streams_with([], []),
])
def test_photo_location_without_usable_streams(streams):
    assert query.get_photo_location(Obj(start_date=START), streams, photo_at(10)) is None


@pytest.mark.parametrize("seconds, expected", [
    (-5, None),                 # before the start
    (0, [5, 5]),
    (40, [6, 6]),
    (100, [7, 7]),
    (200, None),                # after the end
    (86400 + 30, None),         # a day later, not 30 s in
])
def test_photo_location(seconds, expected):
    streams = streams_with([0, 50, 100], [[5, 5], [6, 6], [7, 7]])
    assert query.get_photo_location(Obj(start_date=START), streams, photo_at(seconds)) == expected


@pytest.fixture
def activity_with_photo(strava, athlete_dir):
    d = make_activity(id=31)
    strava.activities[31] = d
    save_cached_activity(athlete_dir, d)
    strava.photos[31] = [make_photo(created_at="2026-01-02T08:00:40Z", location=[1.0, 2.0])]
    return d


def test_get_photos_without_latlng_skips_streams(logged_in, strava, activity_with_photo):
    r = logged_in.get("/api/get_photos?get_latlng=false&size=2048&id=31")
    assert r.status_code == 200
    photos = json.loads(r.data)
    assert [p['unique_id'] for p in photos] == ["photo-1"]
    assert photos[0]['latlng'] == [1.0, 2.0]     # the photo's own location
    assert strava.calls_of("get_activity_streams") == []


def test_get_photos_names_their_activity(logged_in, strava, activity_with_photo, athlete_dir):
    # the search page's Photos tab links each photo to its activity
    d = make_activity(id=32)
    strava.activities[32] = d
    save_cached_activity(athlete_dir, d)
    strava.photos[32] = [make_photo(unique_id="photo-2")]
    r = logged_in.get("/api/get_photos?get_latlng=false&size=2048&id=31,32")
    photos = sorted(json.loads(r.data), key=lambda p: p['unique_id'])
    assert [(p['unique_id'], p['activity_id']) for p in photos] == [("photo-1", 31), ("photo-2", 32)]


def test_get_photos_places_photo_on_track(logged_in, strava, activity_with_photo):
    strava.streams[31] = {'time': make_stream([0, 50, 100]),
                          'latlng': make_stream([[5.0, 5.0], [6.0, 6.0], [7.0, 7.0]])}
    r = logged_in.get("/api/get_photos?get_latlng=true&size=2048&id=31")
    assert json.loads(r.data)[0]['latlng'] == [6.0, 6.0]


def test_get_photos_for_activity_without_gps(logged_in, strava, activity_with_photo):
    # indoor activity: no streams at all
    r = logged_in.get("/api/get_photos?get_latlng=true&size=2048&id=31")
    assert r.status_code == 200
    assert json.loads(r.data)[0]['latlng'] == [1.0, 2.0]


def test_get_photos_only_for_own_activities(logged_in, strava):
    strava.photos[99] = [make_photo()]
    r = logged_in.get("/api/get_photos?id=99")
    assert json.loads(r.data) == []
    assert strava.calls_of("get_activity_photos") == []


def test_load_photos_skips_corrupt_files(app, athlete_dir):
    photos_dir = athlete_dir / "activities" / "31" / "photos" / "0"
    photos_dir.mkdir(parents=True)
    (photos_dir / "a.json").write_text(to_model(model.ActivityPhoto, make_photo(unique_id="good-1")).model_dump_json())
    (photos_dir / "b.json").write_text("{broken")
    (photos_dir / "c.json").write_text(to_model(model.ActivityPhoto, make_photo(unique_id="good-2")).model_dump_json())

    class A:
        id = athlete_dir.name
    with app.app_context():
        photos = query.load_photos(None, A(), "31")
    assert sorted(p.unique_id for p in photos) == ["good-1", "good-2"]


# --- pages -------------------------------------------------------------------------

class IdCollector(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids = set()

    def handle_starttag(self, tag, attrs):
        self.ids.update(v for k, v in attrs if k == "id")


def test_sync_page_has_status_cells_for_its_scripts(logged_in):
    html = logged_in.get("/sync").data.decode()
    parser = IdCollector()
    parser.feed(html)
    used = set(re.findall(r"'(\w+_status)'", html))
    assert used and used <= parser.ids


def test_index_shows_connect_button_when_logged_out(client):
    r = client.get("/")
    assert r.status_code == 200
    assert b"https://www.strava.com/oauth/authorize" in r.data


def test_index_redirects_to_search_when_logged_in(logged_in):
    r = logged_in.get("/")
    assert r.status_code == 302
    assert r.headers['Location'] == "/search"


def test_search_page(logged_in):
    assert logged_in.get("/search").status_code == 200


def test_get_photos_skips_activities_without_photos(logged_in, strava, athlete_dir):
    """ the summary has the photo count: no strava requests for activities
        without photos """
    d = make_activity(id=32, total_photo_count=0)
    strava.activities[32] = d
    save_cached_activity(athlete_dir, d)
    r = logged_in.get("/api/get_photos?get_latlng=true&size=2048&id=32")
    assert json.loads(r.data) == []
    assert strava.requests == 0



@pytest.mark.parametrize("pref, kind, labels, absent", [
    ("meters", "Run", ["Pace (moving)", "Speed (moving)", "Speed (elapsed)", "Elevation gain per km"], []),
    ("feet", "Run", ["Speed (elapsed)", "Elevation gain per mi"], []),
    # rides show speed already: not twice
    ("meters", "Ride", ["Speed (moving)", "Elevation gain per km"], ["Pace (moving)"]),
])
def test_activity_page_shows_speed_and_gain_per_distance(logged_in, strava, pref, kind, labels, absent):
    strava.athlete['measurement_preference'] = pref
    strava.add_activity(id=55, type=kind)
    page = logged_in.get("/activity?id=55").get_data(as_text=True)
    for label in labels:
        assert f'<div class="label">{label}</div>' in page
    for label in absent:
        assert f'<div class="label">{label}</div>' not in page
    if kind == "Ride":
        assert page.count('<div class="label">Speed (moving)</div>') == 1


def test_activity_page_without_distance_has_no_rates(logged_in, strava):
    strava.add_activity(id=56, type="WeightTraining", name="Strength", distance=0.0,
                        average_speed=0.0, start_latlng=None)
    page = logged_in.get("/activity?id=56").get_data(as_text=True)
    assert '<div class="label">Elapsed time</div>' in page
    for label in ("Pace (moving)", "Speed (moving)", "Elevation gain per km"):
        assert f'<div class="label">{label}</div>' not in page


def test_activity_page_shows_photos_the_summary_misses(logged_in, strava, athlete_dir):
    """ strava's summaries of some older activities say 0 photos when
        there are some: the activity page fetches the detailed activity,
        and its count is the right one """
    summary = make_activity(id=34, total_photo_count=0)
    save_cached_activity(athlete_dir, summary)
    strava.activities[34] = {**summary, 'total_photo_count': 7}
    strava.photos[34] = [make_photo(created_at="2026-01-02T08:00:40Z", location=[1.0, 2.0])]
    assert logged_in.get("/activity?id=34").status_code == 200
    r = logged_in.get("/api/get_photos?get_latlng=false&size=2048&id=34")
    assert [p['unique_id'] for p in json.loads(r.data)] == ["photo-1"]

def test_get_photos_stops_at_the_rate_limit(logged_in, strava, athlete_dir, activity_with_photo):
    d = make_activity(id=33, total_photo_count=1)
    strava.activities[33] = d
    save_cached_activity(athlete_dir, d)
    strava.photos[33] = [make_photo(unique_id="photo-2")]
    logged_in.get("/api/get_photos?get_latlng=false&size=2048&id=31")
    strava.too_many = True
    r = logged_in.get("/api/get_photos?get_latlng=false&size=2048&id=31,33")
    assert r.status_code == 429
    # the photos saved before, and background work pauses
    assert [p['unique_id'] for p in json.loads(r.data)['photos']] == ["photo-1"]
    assert json.load(open(os.path.join(logged_in.application.instance_path, "ratelimit.json")))['blocked_until'] > 0


PLACEHOLDER = "https://assets.example/assets/media/placeholder-photo@4x-0123.png"


def test_get_photos_gives_one_url_and_size(logged_in, strava, activity_with_photo):
    r = logged_in.get("/api/get_photos?get_latlng=false&size=2048&id=31")
    photo = json.loads(r.data)[0]
    assert (photo['url'], photo['size']) == ("https://photos.example/p1.jpg", [2048, 1536])


def test_get_photos_marks_strava_placeholders(logged_in, strava, activity_with_photo):
    """ for some older photos strava gives a placeholder, in another size
        than the one asked for: no picture to show, but the page counts them """
    strava.photos[31].append(make_photo(unique_id="photo-2", urls={'1800': PLACEHOLDER},
                                        sizes={'1800': [1372, 1000]}))
    r = logged_in.get("/api/get_photos?get_latlng=false&size=2048&id=31")
    assert sorted((p['unique_id'], p['url']) for p in json.loads(r.data)) == [
        ("photo-1", "https://photos.example/p1.jpg"), ("photo-2", None)]


def test_get_photos_takes_another_size_if_needed(logged_in, strava, activity_with_photo):
    strava.photos[31] = [make_photo(urls={'1800': "https://photos.example/p1-1800.jpg"},
                                    sizes={'1800': [1800, 1200]})]
    r = logged_in.get("/api/get_photos?get_latlng=false&size=2048&id=31")
    photo = json.loads(r.data)[0]
    assert (photo['url'], photo['size']) == ("https://photos.example/p1-1800.jpg", [1800, 1200])
