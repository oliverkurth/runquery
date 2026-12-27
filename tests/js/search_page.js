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
        marker: p => ({p, bindPopup() {}}),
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
    const fields = {};
    context.document.getElementById = id => fields[id] ??= {};
    context.display_stats({
        minimum: {dist: '2.00 km', elevation: '50 m', time: '0:10:00'},
        maximum: {dist: '10.00 km', elevation: '100 m', time: '0:55:00'},
        per_dist: {pace: '5:25 /km', elevation: '12.5 m/km'},
    });
    assert.strictEqual(fields.stats_minimum_dist.textContent, '2.00 km');
    assert.strictEqual(fields.stats_maximum_time.textContent, '0:55:00');
    assert.strictEqual(fields.stats_gain_per_dist.textContent, '12.5 m/km');
    context.display_stats({});
    for (const field of Object.values(fields)) {
        assert.strictEqual(field.textContent, '–');
    }
};

tests['the photo status tells when Strava refused'] = () => {
    const {context} = make_page();
    assert.strictEqual(context.photos_status(200, 3), '· 3 photos');
    assert.match(context.photos_status(429, 2), /^· 2 photos, Strava's request limit is reached/);
    assert.strictEqual(context.photos_status(500, 0), '· could not load the photos (error 500)');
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
