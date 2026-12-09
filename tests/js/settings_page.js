// Runs the inline script of the rendered settings page, given as a file
// (tests/test_js.py renders the page), against a fake page and server.

const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const STATIC = path.join(__dirname, '..', '..', 'runquery', 'static');
const page_script = fs.readFileSync(process.argv[2], 'utf8');

function make_page(input_value, confirmed) {
    const page = {requests: [], elements: {}, location: {href: '', reloaded: 0}, updates: 0};
    for (const id of ['batch_size', 'batch_size_status', 'delete_athlete_status']) {
        page.elements[id] = {value: '', innerHTML: ''};
    }
    page.elements.batch_size.value = input_value;
    page.location.reload = () => { page.location.reloaded += 1; };
    const context = {
        document: {getElementById: id => page.elements[id]},
        window: {location: page.location},
        confirm: () => confirmed,
        sync: {update: () => { page.updates += 1; }},
        console,
    };
    vm.createContext(context);
    vm.runInContext(fs.readFileSync(path.join(STATIC, 'functions.js'), 'utf8'), context);
    context.async_post_json = (url, body, callback) =>
        page.requests.push([url, JSON.parse(JSON.stringify(body)), callback]);
    vm.runInContext(page_script, context);
    page.context = context;
    page.answer = (status, body) => {
        const [url, sent, callback] = page.requests.shift();
        callback(status, body, null);
        return [url, sent];
    };
    page.status = () => page.elements.batch_size_status.innerHTML;
    return page;
}

const tests = {};

for (const value of ['', 'abc', '0', '-5', '1.5', '100001', '25x']) {
    tests[`batch size "${value}" is refused`] = () => {
        const page = make_page(value);
        page.context.save_batch_size();
        assert.deepStrictEqual(page.requests, []);
        assert.strictEqual(page.status(), 'Please enter a number from 1 to 100000.');
    };
}

tests['a batch size is saved'] = () => {
    const page = make_page(' 25 ');
    page.context.save_batch_size();
    assert.deepStrictEqual(page.answer(200, {batch_size: 25}), ['/api/settings', {batch_size: 25}]);
    assert.strictEqual(page.status(), 'Saved.');
    assert.strictEqual(page.updates, 1);
};

tests['saving when logged out goes to the login'] = () => {
    const page = make_page('25');
    page.context.save_batch_size();
    page.answer(401, {error: 'unauthorized'});
    assert.strictEqual(page.location.href, '/login?page=/settings');
};

tests['a server error is shown'] = () => {
    const page = make_page('25');
    page.context.save_batch_size();
    page.answer(500, null);
    assert.strictEqual(page.status(), 'Error 500');
};

tests['delete asks first'] = () => {
    const page = make_page('25', false);
    page.context.delete_athlete();
    assert.deepStrictEqual(page.requests, []);
};

tests['delete reloads the page'] = () => {
    const page = make_page('25', true);
    page.context.delete_athlete();
    assert.deepStrictEqual(page.answer(200, {success: 'ok'}), ['/api/delete_athlete', {}]);
    assert.strictEqual(page.location.reloaded, 1);
};

tests['a failed delete is shown'] = () => {
    const page = make_page('25', true);
    page.context.delete_athlete();
    page.answer(500, null);
    assert.strictEqual(page.elements.delete_athlete_status.innerHTML, 'Error 500');
    assert.strictEqual(page.location.reloaded, 0);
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
