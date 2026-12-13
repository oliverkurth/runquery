// Tests for runquery/static/photos.js, with a fake document and Masonry.

const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const STATIC = path.join(__dirname, '..', '..', 'runquery', 'static');

function element(tag) {
    return {
        tag, children: [], className: '',
        appendChild(child) {
            // a fragment hands over its children
            this.children.push(...(child.tag == 'fragment' ? child.children : [child]));
            child.parent = this;
            return child;
        },
        remove() { this.removed = true; },
    };
}

function make_page() {
    const masonries = [];
    const context = {
        console,
        document: {
            createElement: element,
            createDocumentFragment: () => element('fragment'),
        },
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
    return {page: context, masonries};
}

const photo = (url, size, extra) => Object.assign({url, size, caption: ''}, extra);

const tests = {};

tests['wide photos take more columns'] = () => {
    const {page} = make_page();
    assert.strictEqual(page.photo_item_class([2048, 1536]), 'grid-item');
    assert.strictEqual(page.photo_item_class(null), 'grid-item');
    assert.strictEqual(page.photo_item_class([2500, 1000]), 'grid-item2');
    assert.strictEqual(page.photo_item_class([4000, 1000]), 'grid-item3');
};

tests['photos without links'] = () => {
    const {page, masonries} = make_page();
    const grid = element('div');
    const msnry = page.fill_photo_grid(grid, [photo('a.jpg', [3, 2], {caption: 'Lake'})], null);
    assert.strictEqual(grid.children.length, 1);
    const img = grid.children[0].children[0];
    assert.strictEqual(img.tag, 'img');
    assert.strictEqual(img.src, 'a.jpg');
    assert.strictEqual(img.alt, 'Lake');
    assert.strictEqual(msnry, masonries[0]);
    assert.strictEqual(msnry.laid_out, 1);   // once the images are loaded
};

tests['each photo links to what link() gives'] = () => {
    const {page} = make_page();
    const grid = element('div');
    const link = p => p.activity_id == 1 ? {href: '/activity?id=1', title: 'Morning Run'} : null;
    page.fill_photo_grid(grid, [
        photo('a.jpg', [3, 2], {activity_id: 1}),
        photo('b.jpg', [3, 2], {activity_id: 2}),
    ], link);
    const [first, second] = grid.children;
    assert.strictEqual(first.children[0].tag, 'a');
    assert.strictEqual(first.children[0].href, '/activity?id=1');
    assert.strictEqual(first.children[0].title, 'Morning Run');
    assert.strictEqual(first.children[0].children[0].src, 'a.jpg');
    // no link: just the image
    assert.strictEqual(second.children[0].tag, 'img');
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
