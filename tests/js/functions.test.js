// Tests of static/functions.js, the helpers every page loads.

const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const STATIC = path.join(__dirname, '..', '..', 'runquery', 'static');

// a page whose requests are answered with the given status and text
function make_page(status, text) {
    class FakeRequest {
        open() {}
        setRequestHeader() {}
        send() {
            this.readyState = 4;
            this.status = status;
            this.responseText = text;
            this.onreadystatechange();
        }
    }
    const context = {XMLHttpRequest: FakeRequest, console};
    vm.createContext(context);
    vm.runInContext(fs.readFileSync(path.join(STATIC, 'functions.js'), 'utf8'), context);
    return context;
}

function answer(page, send) {
    let got = null;
    send(page, (status, result, data) => { got = [status, result, data]; });
    return got;
}

const tests = {};

tests['answers are parsed'] = () => {
    const page = make_page(200, '{"a": 1}');
    const get = answer(page, (p, cb) => p.async_request('/x', cb, 'd'));
    assert.deepStrictEqual(JSON.parse(JSON.stringify(get)), [200, {a: 1}, 'd']);
};

tests['an error page still reaches the callback'] = () => {
    const page = make_page(500, '<!doctype html><title>500 Internal Server Error</title>');
    assert.deepStrictEqual(answer(page, (p, cb) => p.async_request('/x', cb, null)), [500, null, null]);
    assert.deepStrictEqual(answer(page, (p, cb) => p.async_post_json('/x', {}, cb, null)), [500, null, null]);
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
