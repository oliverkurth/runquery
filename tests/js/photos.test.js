// Tests for runquery/static/photos.js, with a fake document and Masonry.

const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const STATIC = path.join(__dirname, '..', '..', 'runquery', 'static');

// as much of a DOM element as photos.js uses
function element(tag) {
    const classes = new Set();
    return {
        tag, children: [], className: '', attributes: {}, listeners: {}, hidden: false,
        appendChild(child) {
            // a fragment hands over its children
            this.children.push(...(child.tag == 'fragment' ? child.children : [child]));
            child.parent = this;
            return child;
        },
        setAttribute(name, value) { this.attributes[name] = value; },
        addEventListener(type, listener) { (this.listeners[type] ||= []).push(listener); },
        dispatch(type, event = {}) {
            for (const listener of this.listeners[type] || [])
                listener({target: this, preventDefault() {}, ...event});
        },
        focus() { context_document.activeElement = this; },
        remove() { this.removed = true; },
        classList: {
            add: name => classes.add(name),
            remove: name => classes.delete(name),
            contains: name => classes.has(name),
        },
    };
}

let context_document = null;

function make_page() {
    const masonries = [];
    const loaded = [];
    const document = {
        createElement: element,
        createDocumentFragment: () => element('fragment'),
        body: element('body'),
        activeElement: null,
        listeners: {},
        addEventListener(type, listener) { (this.listeners[type] ||= []).push(listener); },
        key(key) {
            for (const listener of this.listeners.keydown || [])
                listener({key, preventDefault() {}});
        },
    };
    context_document = document;
    const context = {
        console, Math, document,
        Image: function() { loaded.push(this); },
        Masonry: function(grid, options) {
            this.grid = grid;
            this.options = options;
            this.layout = () => { this.laid_out = (this.laid_out || 0) + 1; };
            this.destroy = () => { this.destroyed = true; };
            masonries.push(this);
        },
        imagesLoaded: (grid, callback) => callback(),
    };
    vm.createContext(context);
    vm.runInContext(fs.readFileSync(path.join(STATIC, 'photos.js'), 'utf8'), context);
    return {page: context, masonries, document, loaded};
}

const photo = (url, size, extra) => Object.assign({url, size, caption: ''}, extra);
const three = () => [photo('a.jpg', [3, 2], {caption: 'Lake'}), photo('b.jpg', [3, 2]), photo('c.jpg', [3, 2])];

const tests = {};

tests['wide photos take more columns'] = () => {
    const {page} = make_page();
    assert.strictEqual(page.photo_item_class([2048, 1536]), 'grid-item');
    assert.strictEqual(page.photo_item_class(null), 'grid-item');
    assert.strictEqual(page.photo_item_class([2500, 1000]), 'grid-item2');
    assert.strictEqual(page.photo_item_class([4000, 1000]), 'grid-item3');
};

tests['the grid lays out the photos'] = () => {
    const {page, masonries} = make_page();
    const grid = element('div');
    const msnry = page.fill_photo_grid(grid, [photo('a.jpg', [3, 2], {caption: 'Lake'})], () => {});
    assert.strictEqual(grid.children.length, 1);
    const img = grid.children[0].children[0].children[0];
    assert.strictEqual(img.tag, 'img');
    assert.strictEqual(img.src, 'a.jpg');
    assert.strictEqual(img.alt, 'Lake');
    assert.strictEqual(msnry, masonries[0]);
    assert.strictEqual(msnry.laid_out, 1);   // once the images are loaded
};

tests['clicking a grid photo opens it by its index'] = () => {
    const {page} = make_page();
    const grid = element('div');
    const opened = [];
    page.fill_photo_grid(grid, three(), index => opened.push(index));
    const button = grid.children[2].children[0];
    assert.strictEqual(button.tag, 'button');
    assert.strictEqual(button.className, 'grid-photo');
    button.dispatch('click');
    assert.deepStrictEqual(opened, [2]);
};

tests['clearing removes the photos and the layout'] = () => {
    const {page} = make_page();
    const items = [element('div'), element('div')];
    const grid = {querySelectorAll: () => items};
    const msnry = {destroy() { this.destroyed = true; }};
    page.clear_photo_grid(grid, msnry);
    assert.ok(msnry.destroyed);
    assert.ok(items.every(item => item.removed));
    page.clear_photo_grid(grid, null);   // nothing laid out yet
};

tests['viewer steps stop at both ends'] = () => {
    const {page} = make_page();
    assert.strictEqual(page.viewer_step(0, 3, 1), 1);
    assert.strictEqual(page.viewer_step(2, 3, 1), null);
    assert.strictEqual(page.viewer_step(0, 3, -1), null);
    assert.strictEqual(page.viewer_step(1, 3, -1), 0);
};

tests['the viewer opens at the photo and steps through the others'] = () => {
    const {page, document, loaded} = make_page();
    const viewer = page.photo_viewer(null);
    assert.strictEqual(viewer.root.hidden, true);

    viewer.open(three(), 1);
    assert.strictEqual(viewer.root.hidden, false);
    assert.ok(document.body.classList.contains('photo-viewer-open'));
    assert.strictEqual(viewer.img.src, 'b.jpg');
    assert.strictEqual(viewer.counter.textContent, '2 / 3');
    assert.strictEqual(viewer.prev_button.hidden, false);
    assert.strictEqual(viewer.next_button.hidden, false);
    // the neighbours load ahead
    assert.deepStrictEqual(loaded.map(image => image.src), ['a.jpg', 'c.jpg']);

    viewer.prev_button.dispatch('click');
    assert.strictEqual(viewer.img.src, 'a.jpg');
    assert.strictEqual(viewer.text.textContent, 'Lake');
    assert.strictEqual(viewer.prev_button.hidden, true);   // the first photo

    document.key('ArrowRight');
    document.key('ArrowRight');
    assert.strictEqual(viewer.counter.textContent, '3 / 3');
    assert.strictEqual(viewer.next_button.hidden, true);   // the last photo
    document.key('ArrowRight');
    assert.strictEqual(viewer.img.src, 'c.jpg');
    document.key('ArrowLeft');
    assert.strictEqual(viewer.img.src, 'b.jpg');
};

tests['the viewer closes, and gives the focus back'] = () => {
    const {page, document} = make_page();
    const viewer = page.photo_viewer(null);
    const opener = element('button');
    opener.focus();

    viewer.open(three(), 0);
    document.key('Escape');
    assert.strictEqual(viewer.root.hidden, true);
    assert.ok(!document.body.classList.contains('photo-viewer-open'));
    assert.strictEqual(document.activeElement, opener);

    // keys do nothing while it's closed
    document.key('ArrowRight');
    assert.strictEqual(viewer.index, 0);

    // a click beside the photo closes it, a click on the photo doesn't
    viewer.open(three(), 0);
    viewer.root.dispatch('click', {target: viewer.img});
    assert.strictEqual(viewer.root.hidden, false);
    viewer.root.dispatch('click');
    assert.strictEqual(viewer.root.hidden, true);
};

tests['swiping sideways changes the photo'] = () => {
    const {page} = make_page();
    const viewer = page.photo_viewer(null);
    viewer.open(three(), 1);
    const swipe = (x0, y0, x1, y1) => {
        viewer.root.dispatch('touchstart', {changedTouches: [{clientX: x0, clientY: y0}]});
        viewer.root.dispatch('touchend', {changedTouches: [{clientX: x1, clientY: y1}]});
    };
    swipe(300, 200, 100, 210);      // to the left: the next photo
    assert.strictEqual(viewer.index, 2);
    swipe(100, 200, 300, 190);      // to the right: the previous one
    assert.strictEqual(viewer.index, 1);
    swipe(100, 200, 130, 200);      // too short
    swipe(100, 100, 200, 400);      // mostly down
    assert.strictEqual(viewer.index, 1);
};

tests['the viewer links each photo as link() says'] = () => {
    const {page} = make_page();
    const link = p => p.url == 'a.jpg' ? {href: '/activity?id=7', title: 'Lake loop'} : null;
    const viewer = page.photo_viewer(link);
    viewer.open(three(), 0);
    assert.strictEqual(viewer.anchor.hidden, false);
    assert.strictEqual(viewer.anchor.href, '/activity?id=7');
    assert.strictEqual(viewer.anchor.textContent, 'Lake loop');
    viewer.step(1);
    assert.strictEqual(viewer.anchor.hidden, true);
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
