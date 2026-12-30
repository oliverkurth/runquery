// Tests of static/locate.js, the "go to my location" button of the map,
// with a fake Leaflet and map.

const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const STATIC = path.join(__dirname, '..', '..', 'runquery', 'static');

function make_element() {
    return {
        attributes: {}, textContent: '',
        setAttribute(name, value) { this.attributes[name] = value; },
        classList: {toggle(name, on) { this.on = on; }},
    };
}

function make_page({zoom = 5, secure = true} = {}) {
    const map = {
        handlers: {}, requests: [], views: [], layers: [],
        on(type, handler) { this.handlers[type] = handler; },
        locate(options) { this.requests.push(options); },
        getZoom: () => zoom,
        setView(latlng, z) { this.views.push([latlng, z]); },
        removeLayer(layer) { this.layers = this.layers.filter(l => l !== layer); },
    };
    const elements = {};
    const L = {
        control: () => ({addTo() { this.onAdd(map); return this; }}),
        DomUtil: {create: (tag, name) => elements[name.split(' ').pop()] = make_element()},
        DomEvent: {
            disableClickPropagation() {},
            preventDefault() {},
            on(element, type, handler) { element[type] = () => handler({}); },
        },
        circle: (latlng, options) => ({latlng, options}),
        circleMarker: (latlng, options) => ({latlng, options}),
        layerGroup: items => ({items, addTo(m) { m.layers.push(this); return this; }}),
    };
    const timers = [];
    const context = {L, window: {isSecureContext: secure}, clearTimeout() {},
                     setTimeout: f => { timers.push(f); }};
    vm.createContext(context);
    vm.runInContext(fs.readFileSync(path.join(STATIC, 'locate.js'), 'utf8'), context);
    context.add_locate_control(map);
    return {context, map, timers, button: elements['locate-button'], message: elements['locate-message']};
}

const tests = {};

tests['the position is only asked for when the button is clicked'] = () => {
    const {map, button} = make_page();
    assert.strictEqual(map.requests.length, 0);
    button.click();
    assert.strictEqual(map.requests.length, 1);
    assert.strictEqual(button.classList.on, true);
    button.click();                                     // still looking
    assert.strictEqual(map.requests.length, 1);
};

tests['the map goes to the position and marks it once'] = () => {
    const {map, button} = make_page({zoom: 5});
    for (const latlng of ['here', 'there']) {
        button.click();
        map.handlers.locationfound({latlng, accuracy: 20});
        assert.strictEqual(button.classList.on, false);
    }
    assert.deepStrictEqual(map.views, [['here', 13], ['there', 13]]);
    assert.strictEqual(map.layers.length, 1);
    assert.strictEqual(map.layers[0].items[0].latlng, 'there');
    assert.strictEqual(map.layers[0].items[0].options.radius, 20);
};

tests['a closer zoom is kept'] = () => {
    const {map, button} = make_page({zoom: 17});
    button.click();
    map.handlers.locationfound({latlng: 'here', accuracy: 20});
    assert.deepStrictEqual(map.views, [['here', 17]]);
};

tests['errors are shown for a while, and the button works again'] = () => {
    const {map, timers, button, message} = make_page();
    button.click();
    map.handlers.locationerror({code: 1});
    assert.match(message.textContent, /blocked/);
    assert.strictEqual(map.views.length, 0);
    timers[0]();
    assert.strictEqual(message.textContent, '');
    button.click();
    assert.strictEqual(map.requests.length, 2);
};

tests['the message tells what is wrong'] = () => {
    const {context} = make_page();
    assert.match(context.locate_error(1, false), /HTTPS/);
    assert.match(context.locate_error(3, true), /too long/);
    assert.match(context.locate_error(2, true), /not available/);
    assert.match(context.locate_error(0, true), /not available/);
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
