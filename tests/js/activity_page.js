// Runs the inline script of the rendered activity page, given as a file
// (tests/test_js.py renders the page).

const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const STATIC = path.join(__dirname, '..', '..', 'runquery', 'static');
const page_script = fs.readFileSync(process.argv[2], 'utf8');

function make_page() {
    const L = {layerGroup: items => ({items})};
    const context = {L, document: {}, window: {}, console};
    vm.createContext(context);
    vm.runInContext(fs.readFileSync(path.join(STATIC, 'functions.js'), 'utf8'), context);
    vm.runInContext(page_script, context);
    return context;
}

const tests = {};

tests['the note says when Strava lost photos'] = () => {
    const page = make_page();
    assert.strictEqual(page.photos_note(0, 0), 'This activity has no photos.');
    assert.strictEqual(page.photos_note(3, 0), '');
    assert.strictEqual(page.photos_note(11, 1), '1 photo is no longer available at Strava.');
    assert.strictEqual(page.photos_note(11, 22), '22 photos are no longer available at Strava.');
    assert.strictEqual(page.photos_note(0, 2), '2 photos are no longer available at Strava.');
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
