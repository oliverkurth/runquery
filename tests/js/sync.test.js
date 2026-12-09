// Runs static/sync.js against a fake page and fake server responses.
// Run with: node tests/js/sync.test.js (tests/test_js.py does that).

const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const STATIC = path.join(__dirname, '..', '..', 'runquery', 'static');

// --- the fake page -------------------------------------------------------------

function make_page() {
    const page = {
        requests: [],       // [method, url, body, callback]
        timers: [],         // [fn, ms]
        location: {href: ''},
        element: null,
    };

    const BUTTON = /<button type="button" class="btn btn-sm btn-outline-(?:primary|secondary)" data-action="([a-z]+)">([^<]*)<\/button>/g;
    let html = '';
    let buttons = [];
    page.element = {
        get innerHTML() { return html; },
        set innerHTML(value) {
            html = value;
            buttons = [...value.matchAll(BUTTON)].map(m => {
                const button = {action: m[1], label: m[2], onclick: null};
                button.getAttribute = name => (name == 'data-action' ? button.action : null);
                return button;
            });
        },
        querySelectorAll(selector) {
            assert.strictEqual(selector, 'button');
            return buttons;
        },
        get buttons() { return buttons; },
        get text() { return html.replace(/<button[^>]*>[^<]*<\/button>/g, '').trim(); },
    };

    const context = {
        document: {getElementById: id => (id == 'sync_status' ? page.element : null)},
        window: {location: page.location},
        setTimeout: (fn, ms) => { page.timers.push([fn, ms]); return page.timers.length; },
        clearTimeout: id => { if (id) page.timers[id - 1] = null; },
        encodeURIComponent,
        Date,
        console,
    };
    vm.createContext(context);
    vm.runInContext(fs.readFileSync(path.join(STATIC, 'functions.js'), 'utf8'), context);
    // the server: requests are answered by the test
    context.async_request = (url, callback) => page.requests.push(['GET', url, null, callback]);
    // what is sent, as the server gets it
    context.async_post_json = (url, body, callback) =>
        page.requests.push(['POST', url, JSON.parse(JSON.stringify(body)), callback]);
    vm.runInContext(fs.readFileSync(path.join(STATIC, 'sync.js'), 'utf8'), context);

    page.context = context;
    page.done = 0;
    page.widget = () => context.sync_widget('sync_status', '/search', () => { page.done += 1; });

    // answer the oldest open request
    page.answer = (status, body) => {
        const [method, url, sent, callback] = page.requests.shift();
        callback(status, body, null);
        return [method, url, sent];
    };
    page.pending_timers = () => page.timers.filter(t => t !== null);
    // run the timers that are due
    page.tick = () => {
        const due = page.pending_timers();
        page.timers = [];
        for (const [fn, ms] of due) {
            assert.strictEqual(ms, 3000);
            fn();
        }
    };
    page.click = label => {
        const button = page.element.buttons.find(b => b.label == label);
        assert.ok(button, `no button "${label}" in: ${page.element.innerHTML}`);
        button.onclick({target: button});
    };
    page.labels = () => page.element.buttons.map(b => b.label);
    return page;
}

function status(overrides) {
    return Object.assign({
        count: 100, newest: '2026-09-07', oldest: '2026-05-31', reached_end: false,
        job: null, paused_until: null, batch_size: 100,
    }, overrides);
}

function running(overrides) {
    return status({job: Object.assign({kind: 'older', count: 100, done: 0, error: null}, overrides)});
}

// --- tests ---------------------------------------------------------------------

const tests = {};

tests['shows what is loaded, with load buttons'] = () => {
    const page = make_page();
    page.widget();
    assert.deepStrictEqual(page.answer(200, status()), ['GET', '/api/sync_status', null]);
    assert.strictEqual(page.element.text, 'Showing your 100 most recent activities, back to 2026-05-31.');
    assert.deepStrictEqual(page.labels(), ['Load 100 more', 'Load all']);
    assert.strictEqual(page.pending_timers().length, 0);
    assert.strictEqual(page.done, 0);
};

tests['the batch size comes from the server'] = () => {
    const page = make_page();
    page.widget();
    page.answer(200, status({batch_size: 25}));
    assert.deepStrictEqual(page.labels(), ['Load 25 more', 'Load all']);
    page.click('Load 25 more');
    assert.deepStrictEqual(page.answer(200, running({count: 25})),
                           ['POST', '/api/sync', {kind: 'older', count: 25}]);
};

tests['load more: follows the fetch, then tells the page'] = () => {
    const page = make_page();
    page.widget();
    page.answer(200, status());
    page.click('Load 100 more');
    assert.deepStrictEqual(page.answer(200, running()), ['POST', '/api/sync', {kind: 'older', count: 100}]);
    assert.strictEqual(page.element.text, 'Loading activities from Strava: 100 loaded, 0 of 100 more...');
    assert.deepStrictEqual(page.labels(), ['Cancel']);
    assert.strictEqual(page.pending_timers().length, 1);

    page.tick();
    assert.deepStrictEqual(page.answer(200, running({done: 60})), ['GET', '/api/sync_status', null]);
    assert.strictEqual(page.element.text, 'Loading activities from Strava: 100 loaded, 60 of 100 more...');
    assert.strictEqual(page.done, 0);

    page.tick();
    page.answer(200, status({count: 200, oldest: '2026-01-31'}));
    assert.strictEqual(page.done, 1);
    assert.strictEqual(page.pending_timers().length, 0);
    assert.strictEqual(page.element.text, 'Showing your 200 most recent activities, back to 2026-01-31.');
};

tests['load all sends no count'] = () => {
    const page = make_page();
    page.widget();
    page.answer(200, status());
    page.click('Load all');
    const [, url, sent] = page.answer(200, running({count: null}));
    assert.strictEqual(url, '/api/sync');
    assert.deepStrictEqual(sent, {kind: 'older'});
    assert.strictEqual(page.element.text, 'Loading activities from Strava: 100 loaded...');
};

tests['progress of a newer job'] = () => {
    const page = make_page();
    page.widget();
    page.answer(200, running({kind: 'newer', count: null, done: 3}));
    assert.strictEqual(page.element.text, 'Loading activities from Strava: 100 loaded, 3 new...');
};

tests['start: the buttons of the settings page'] = () => {
    const page = make_page();
    const widget = page.widget();
    page.answer(200, status());
    widget.start('newer');
    assert.deepStrictEqual(page.answer(200, running({kind: 'newer', count: null})),
                           ['POST', '/api/sync', {kind: 'newer'}]);
    widget.start('resync');
    assert.deepStrictEqual(page.answer(200, running({kind: 'resync', count: null})),
                           ['POST', '/api/sync', {kind: 'resync'}]);
    assert.strictEqual(page.pending_timers().length, 1);
};

tests['progress of a resync'] = () => {
    const page = make_page();
    page.widget();
    page.answer(200, running({kind: 'resync', count: null, done: 200}));
    assert.strictEqual(page.element.text, 'Loading all your activities again: 200 so far...');
    assert.deepStrictEqual(page.labels(), ['Cancel']);
    page.tick();
    page.answer(200, running({kind: 'resync', count: null, done: 300}));
    assert.strictEqual(page.pending_timers().length, 1);
};

tests['cancel'] = () => {
    const page = make_page();
    page.widget();
    page.answer(200, running());
    page.click('Cancel');
    assert.deepStrictEqual(page.answer(200, status()), ['POST', '/api/sync_cancel', {}]);
    assert.deepStrictEqual(page.labels(), ['Load 100 more', 'Load all']);
    assert.strictEqual(page.pending_timers().length, 0);
};

tests['a fetch running when the page opens is followed'] = () => {
    const page = make_page();
    page.widget();
    page.answer(200, running());
    page.tick();
    page.answer(200, status());
    assert.strictEqual(page.done, 1);
};

tests['watch: a fetch started by a search'] = () => {
    const page = make_page();
    const widget = page.widget();
    page.answer(200, status());
    widget.watch();
    page.answer(200, running());
    page.tick();
    page.answer(200, status({count: 120}));
    assert.strictEqual(page.done, 1);
};

tests['watch: a fetch that ended before the first look'] = () => {
    const page = make_page();
    const widget = page.widget();
    page.answer(200, status());
    widget.watch();
    page.answer(200, status({count: 101}));
    assert.strictEqual(page.done, 1);
};

tests['no repeated polling: one timer at a time'] = () => {
    const page = make_page();
    const widget = page.widget();
    page.answer(200, running());
    widget.watch();
    page.answer(200, running());
    assert.strictEqual(page.pending_timers().length, 1);
};

tests['a failed fetch: shown escaped, with dismiss and load buttons'] = () => {
    const page = make_page();
    page.widget();
    page.answer(200, running({error: '<img src=x onerror=alert(1)>'}));
    assert.ok(!page.element.innerHTML.includes('<img'), page.element.innerHTML);
    assert.ok(page.element.text.startsWith('Loading activities failed: &lt;img src=x onerror=alert(1)&gt;. '));
    assert.deepStrictEqual(page.labels(), ['Dismiss', 'Load 100 more', 'Load all']);
    assert.strictEqual(page.pending_timers().length, 0);
    page.click('Dismiss');
    assert.strictEqual(page.answer(200, status())[1], '/api/sync_cancel');
};

tests['a fetch that fails while followed: the page searches again'] = () => {
    const page = make_page();
    page.widget();
    page.answer(200, running());
    page.tick();
    page.answer(200, running({error: 'unauthorized'}));
    // the page searches again: what was fetched before the failure shows
    assert.strictEqual(page.done, 1);
    assert.strictEqual(page.pending_timers().length, 0);
};

tests['a pause for the rate limits'] = () => {
    const page = make_page();
    page.widget();
    const until = Date.UTC(2026, 2, 4, 14, 45) / 1000;
    page.answer(200, status({job: {kind: 'older', count: null, done: 200, error: null}, paused_until: until}));
    const time = new Date(until * 1000).toLocaleTimeString([], {hour: '2-digit', minute: '2-digit'});
    assert.ok(page.element.text.endsWith(`Paused for Strava&#39;s rate limits until ${time}.`), page.element.text);
};

tests['everything loaded'] = () => {
    const page = make_page();
    page.widget();
    page.answer(200, status({count: 203, reached_end: true}));
    assert.strictEqual(page.element.text, 'All 203 activities loaded.');
    assert.deepStrictEqual(page.labels(), []);
};

tests['no activities at all'] = () => {
    const page = make_page();
    page.widget();
    page.answer(200, status({count: 0, newest: null, oldest: null, reached_end: true}));
    assert.strictEqual(page.element.text, 'No activities found on Strava.');
    assert.deepStrictEqual(page.labels(), []);
};

tests['nothing loaded yet'] = () => {
    const page = make_page();
    page.widget();
    page.answer(200, status({count: 0, newest: null, oldest: null}));
    assert.strictEqual(page.element.text, 'No activities loaded yet.');
    assert.deepStrictEqual(page.labels(), ['Load 100 more', 'Load all']);
};

tests['logged out: to the login, and back'] = () => {
    const page = make_page();
    page.widget();
    page.answer(401, {error: 'unauthorized'});
    assert.strictEqual(page.location.href, '/login?page=%2Fsearch');
};

tests['a server error is shown'] = () => {
    const page = make_page();
    page.widget();
    page.answer(500, null);
    assert.strictEqual(page.element.text, 'Error 500');
    assert.strictEqual(page.pending_timers().length, 0);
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
