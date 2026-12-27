// Runs the map code of the rendered search page, given as a file
// (tests/test_js.py renders the page), with a fake Leaflet and map.

const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const STATIC = path.join(__dirname, '..', '..', 'runquery', 'static');
const page_script = fs.readFileSync(process.argv[2], 'utf8');

function make_page() {
    const map = {fitted: [], added: [], removeLayer() {}, fitBounds(b) { this.fitted.push(b); }};
    const layer = items => ({items, addTo(m) { m.added.push(this); return this; }});
    const L = {
        latLng: p => ({lat: p[0], lng: p[1]}),
        latLngBounds: (sw, ne) => ({sw: [sw.lat, sw.lng], ne: [ne.lat, ne.lng]}),
        layerGroup: layer,
        marker: p => ({p, bindPopup() {}, handlers: {}, on(type, handler) { this.handlers[type] = handler; }}),
        polyline: (coordinates, options) => ({coordinates, addTo(m) { return this; }, bindPopup() {}}),
        Polyline: {fromEncoded: encoded => {
            assert.ok(encoded, 'decoding an empty track');
            return {getLatLngs: () => [encoded]};
        }},
    };
    const context = {L, document: {}, window: {}, console};
    vm.createContext(context);
    vm.runInContext(fs.readFileSync(path.join(STATIC, 'functions.js'), 'utf8'), context);
    vm.runInContext(page_script, context);
    // made by the page's later script
    context.map = map;
    context.layer_control = {removeLayer() {}, addOverlay() {}};
    return {context, map};
}

function activity(id, start, polyline) {
    return {id, start_latlng: start, polyline, date: '2026-01-0' + id, anchor: '<a>' + id + '</a>'};
}

const indoor = id => activity(id, null, '');
const outdoor = (id, lat, lng) => activity(id, [lat, lng], 'track' + id);

const tests = {};

tests['bounds skip activities without a start point'] = () => {
    const {context} = make_page();
    const b = context.getBounds([indoor(1), outdoor(2, 47, 8), indoor(3), outdoor(4, 46, 9)]);
    assert.deepStrictEqual(JSON.parse(JSON.stringify(b)), {sw: [46, 8], ne: [47, 9]});
};

tests['no bounds without start points'] = () => {
    const {context} = make_page();
    assert.strictEqual(context.getBounds([indoor(1), indoor(2)]), null);
    assert.strictEqual(context.getBounds([]), null);
};

tests['markers and tracks with an indoor activity first'] = () => {
    const {context, map} = make_page();
    const data = [indoor(1), outdoor(2, 47, 8), outdoor(3, 46, 9)];
    context.display_markers(data);
    context.display_tracks(data);
    assert.strictEqual(map.fitted.length, 1);
    assert.strictEqual(context.markers.length, 2);
    assert.deepStrictEqual(JSON.parse(JSON.stringify(context.lines.map(l => l.coordinates[0]))),
                           ['track2', 'track3']);
};

tests['only indoor activities: nothing to draw, no error'] = () => {
    const {context, map} = make_page();
    const data = [indoor(1), indoor(2)];
    context.display_markers(data);
    context.display_tracks(data);
    assert.strictEqual(map.fitted.length, 0);
    assert.strictEqual(context.lines.length, 0);
};

tests['no results: no error'] = () => {
    const {context, map} = make_page();
    context.display_markers([]);
    context.display_tracks([]);
    assert.strictEqual(map.fitted.length, 0);
};

tests['the next search clears the stats when nothing matches'] = () => {
    const {context} = make_page();
    const fields = stats_fields(context);
    context.display_stats({
        minimum: {dist: '2.00 km', elevation: '50 m', time: '0:10:00'},
        maximum: {dist: '10.00 km', elevation: '100 m', time: '0:55:00'},
        per_dist: {pace: '5:25 /km', elevation: '12.5 m/km'},
    });
    assert.strictEqual(fields.stats_minimum_dist.textContent, '2.00 km');
    assert.strictEqual(fields.stats_maximum_time.textContent, '0:55:00');
    assert.strictEqual(fields.stats_gain_per_dist.textContent, '12.5 m/km');
    context.display_stats({});
    for (const [id, field] of Object.entries(fields)) {
        if (id != 'stats_note')
            assert.strictEqual(field.textContent, '–');
    }
};

tests['the stats tell how many activities without distance were left out'] = () => {
    const {context} = make_page();
    const fields = stats_fields(context);
    context.display_stats({skipped: 2, total: {dist: '10.00 km', elevation: '50 m', time: '0:50:00'}});
    assert.strictEqual(fields.stats_note.textContent, '2 activities without distance are not counted.');
    assert.strictEqual(fields.stats_note.hidden, false);
    assert.strictEqual(fields.stats_total_dist.textContent, '10.00 km');
    context.display_stats({skipped: 1});
    assert.strictEqual(fields.stats_note.textContent, '1 activity without distance is not counted.');
    assert.strictEqual(fields.stats_total_dist.textContent, '–');
    context.display_stats({});
    assert.strictEqual(fields.stats_note.textContent, '');
    assert.strictEqual(fields.stats_note.hidden, true);
};

// fake elements for display_stats(), by id
function stats_fields(context) {
    const fields = {};
    context.document.getElementById = id => fields[id] ??= {
        removeAttribute(name) { delete this[name]; },
    };
    return fields;
}

tests['the lowest and highest values link to their activity'] = () => {
    const {context} = make_page();
    const fields = stats_fields(context);
    context.display_stats({
        minimum: {dist: '2.00 km', pace: '5:30 /km'},
        maximum: {dist: '10.00 km', pace: '5:00 /km'},
        per_activity: {pace: '5:15 /km'},
        minimum_of: {dist: {link: '/activity?id=2', name: 'Short'}, pace: {link: '/activity?id=1', name: 'Long'}},
        maximum_of: {dist: {link: '/activity?id=1', name: 'Long'}, pace: {link: '/activity?id=2', name: 'Short'}},
    });
    assert.strictEqual(fields.stats_minimum_pace.textContent, '5:30 /km');
    assert.strictEqual(fields.stats_minimum_pace.href, '/activity?id=1');
    assert.strictEqual(fields.stats_minimum_pace.title, 'Long');
    assert.strictEqual(fields.stats_maximum_dist.href, '/activity?id=1');
    assert.strictEqual(fields.stats_maximum_pace.href, '/activity?id=2');
    assert.strictEqual(fields.stats_per_activity_pace.textContent, '5:15 /km');
    assert.strictEqual(fields.stats_per_activity_pace.href, undefined);
    // a value without an activity, and the next search without matches,
    // link nowhere
    assert.strictEqual(fields.stats_minimum_speed.href, undefined);
    context.display_stats({});
    assert.strictEqual(fields.stats_minimum_pace.textContent, '–');
    assert.strictEqual(fields.stats_minimum_pace.href, undefined);
    assert.strictEqual(fields.stats_maximum_dist.title, undefined);
};

tests['the photo status tells when Strava refused'] = () => {
    const {context} = make_page();
    assert.strictEqual(context.photos_status(200, 3), '· 3 photos');
    assert.match(context.photos_status(429, 2), /^· 2 photos, Strava's request limit is reached/);
    assert.strictEqual(context.photos_status(500, 0), '· could not load the photos (error 500)');
};

tests['the Photos tab tells why it has no photos'] = () => {
    const {context} = make_page();
    assert.strictEqual(context.photos_tab_note(200, 3), '');
    assert.strictEqual(context.photos_tab_note(200, 0), 'The activities found have no photos.');
    assert.match(context.photos_tab_note(429, 2), /: these are the photos found until then\. Try again in 15 minutes\.$/);
    assert.strictEqual(context.photos_tab_note(429, 0), "Strava's request limit is reached. Try again in 15 minutes.");
    assert.strictEqual(context.photos_tab_note(500, 0), 'Could not load the photos (error 500).');
};

// the page elements display_photos_cb writes to
function photo_elements(context) {
    const elements = {};
    for (const id of ['status_photos', 'photos_note', 'photo_count'])
        elements[id] = {textContent: '', hidden: false};
    context.document.getElementById = id => elements[id];
    context.document.querySelector = () => 'grid';
    context.L.divIcon = options => options;
    const grids = [];
    context.fill_photo_grid = (grid, photos, open) => {
        grids.push({grid, photos, open});
        return {layout() {}};
    };
    // the viewer: records what it was asked to show
    const viewers = [];
    context.photo_viewer = link => {
        const viewer = {link, shown: [], open(photos, index) { this.shown.push([photos, index]); }};
        viewers.push(viewer);
        return viewer;
    };
    return {elements, grids, viewers};
}

tests['photos fill the Photos tab and link to their activity'] = () => {
    const {context} = make_page();
    const {elements, grids} = photo_elements(context);
    context.search_count = 4;
    context.activities_by_id = {7: {link: '/activity?id=7', name: 'Lake loop'}};
    context.display_photos_cb(200, [
        {url: 'a.jpg', latlng: [1, 2], activity_id: 7},
        {url: null, latlng: [1, 2], activity_id: 7},     // lost at Strava
        {url: 'b.jpg', latlng: null, activity_id: 8},
    ], 4);
    assert.strictEqual(grids.length, 1);
    // made in the page's context: compare as JSON
    assert.strictEqual(JSON.stringify(grids[0].photos.map(p => p.url)), '["a.jpg","b.jpg"]');
    const links = grids[0].photos.map(context.photo_link);
    assert.strictEqual(JSON.stringify(links), '[{"href":"/activity?id=7","title":"Lake loop"},null]');
    assert.strictEqual(elements.photo_count.textContent, 2);
    assert.strictEqual(elements.photos_note.hidden, true);
};

tests['clicking a photo in the grid or on the map opens the viewer there'] = () => {
    const {context} = make_page();
    const {grids, viewers} = photo_elements(context);
    context.search_count = 1;
    context.display_photos_cb(200, [
        {url: 'a.jpg', latlng: [1, 2], activity_id: 7},
        {url: 'b.jpg', latlng: null, activity_id: 7},     // indoors: not on the map
        {url: 'c.jpg', latlng: [3, 4], activity_id: 8},
    ], 1);
    const markers = context.photo_markers;
    assert.strictEqual(markers.length, 2);

    // the markers are the first and third photo
    markers[0].handlers.click();
    markers[1].handlers.click();
    grids[0].open(1);
    assert.strictEqual(viewers.length, 1);              // one viewer, made once
    const photos = viewers[0].shown[0][0];
    assert.strictEqual(JSON.stringify(viewers[0].shown.map(([, index]) => index)), '[0,2,1]');
    assert.strictEqual(JSON.stringify(photos.map(p => p.url)), '["a.jpg","b.jpg","c.jpg"]');
    assert.strictEqual(viewers[0].link, context.photo_link);
};

tests['photos of an older search are ignored'] = () => {
    const {context} = make_page();
    const {elements, grids} = photo_elements(context);
    context.search_count = 5;
    context.display_photos_cb(200, [{url: 'a.jpg', latlng: [1, 2], activity_id: 7}], 4);
    assert.strictEqual(grids.length, 0);
    assert.strictEqual(elements.status_photos.textContent, '');
};

tests['photos the rate limit cut short are still shown'] = () => {
    const {context} = make_page();
    const {elements, grids} = photo_elements(context);
    context.search_count = 1;
    context.display_photos_cb(429, {error: 'rate limit', photos: [{url: 'a.jpg', latlng: null, activity_id: 7}]}, 1);
    assert.strictEqual(grids[0].photos.length, 1);
    assert.match(elements.photos_note.textContent, /these are the photos found until then/);
};

tests['the type button names the chosen types'] = () => {
    const {context} = make_page();
    assert.strictEqual(context.types_label([]), 'All types');
    assert.strictEqual(context.types_label(['Run']), 'Run');
    assert.strictEqual(context.types_label(['Run', 'Hike']), 'Run, Hike');
};

let failed = 0;
for (const [name, test] of Object.entries(tests)) {
    try {
        test();
        console.log(`ok - ${name}`);
    } catch (e) {
        failed += 1;
        console.log(`FAILED - ${name}\n${e.stack}`);
    }
}
console.log(`${Object.keys(tests).length - failed} passed, ${failed} failed`);
process.exit(failed ? 1 : 0);
