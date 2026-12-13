// The photo grid (Masonry) and photo viewer of the activity and search
// pages. The grid needs masonry.pkgd.js and imagesloaded.pkgd.js.

// the grid item's class: wide photos take two or three columns
function photo_item_class(size) {
    var ratio = size ? size[0] / size[1] : 1;
    if (ratio > 3)
        return 'grid-item3';
    if (ratio > 2)
        return 'grid-item2';
    return 'grid-item';
}

// Adds the photos to the grid and lays it out; returns the Masonry object.
// Clicking a photo calls open(index), its index in photos.
function fill_photo_grid(grid, photos, open) {
    var fragment = document.createDocumentFragment();

    photos.forEach((photo, index) => {
        var elem = document.createElement('div');
        elem.className = photo_item_class(photo.size);

        var button = document.createElement('button');
        button.type = 'button';
        button.className = 'grid-photo';
        button.setAttribute('aria-label', photo.caption || 'Photo ' + (index + 1));
        button.addEventListener('click', () => open(index));

        var img = document.createElement('img');
        img.src = photo.url;
        img.alt = photo.caption || '';
        button.appendChild(img);
        elem.appendChild(button);
        fragment.appendChild(elem);
    });
    grid.appendChild(fragment);

    var msnry = new Masonry(grid, {
        itemSelector: '.grid-item, .grid-item2, .grid-item3',
        columnWidth: '.grid-sizer',
        percentPosition: true
    });

    // lay out again once the images are loaded and their sizes known
    imagesLoaded(grid, function() { msnry.layout(); });
    return msnry;
}

// Takes the photos out of the grid, for the next ones.
function clear_photo_grid(grid, msnry) {
    if (msnry)
        msnry.destroy();
    for (let item of grid.querySelectorAll('.grid-item, .grid-item2, .grid-item3'))
        item.remove();
}

// the index delta photos away, or null past either end
function viewer_step(index, count, delta) {
    var next = index + delta;
    return next >= 0 && next < count ? next : null;
}

// how far a swipe must go to change the photo, in pixels
const SWIPE_DISTANCE = 50;

function viewer_element(tag, className, parent) {
    var elem = document.createElement(tag);
    elem.className = className;
    if (parent)
        parent.appendChild(elem);
    return elem;
}

function viewer_button(className, label, symbol, parent) {
    var button = viewer_element('button', 'pv-button ' + className, parent);
    button.type = 'button';
    button.setAttribute('aria-label', label);
    button.textContent = symbol;
    return button;
}

// A full-window viewer showing one photo at a time, with buttons, arrow
// keys and swipes for the previous and next one. link(photo), if given,
// returns {href, title} for a link under the photo, or null.
function photo_viewer(link) {
    var root = viewer_element('div', 'photo-viewer', document.body);
    root.hidden = true;
    root.setAttribute('role', 'dialog');
    root.setAttribute('aria-modal', 'true');
    root.setAttribute('aria-label', 'Photo');

    var img = viewer_element('img', 'pv-image', root);
    var close_button = viewer_button('pv-close', 'Close', '×', root);
    var prev_button = viewer_button('pv-prev', 'Previous photo', '‹', root);
    var next_button = viewer_button('pv-next', 'Next photo', '›', root);
    var caption = viewer_element('div', 'pv-caption', root);
    var counter = viewer_element('span', 'pv-counter', caption);
    var text = viewer_element('span', 'pv-text', caption);
    var anchor = viewer_element('a', 'pv-link', caption);

    var viewer = {root, img, counter, text, anchor, prev_button, next_button,
                  photos: [], index: 0};
    var opener = null;      // the element to focus again after closing

    viewer.show = function(index) {
        var photo = viewer.photos[index];
        var count = viewer.photos.length;
        viewer.index = index;
        img.src = photo.url;
        img.alt = photo.caption || '';
        counter.textContent = (index + 1) + ' / ' + count;
        text.textContent = photo.caption || '';
        var target = link ? link(photo) : null;
        anchor.hidden = !target;
        if (target) {
            anchor.href = target.href;
            anchor.textContent = target.title;
        }
        prev_button.hidden = viewer_step(index, count, -1) == null;
        next_button.hidden = viewer_step(index, count, 1) == null;
        // load the neighbours, so stepping to them is quick
        for (let delta of [-1, 1]) {
            var near = viewer_step(index, count, delta);
            if (near != null)
                new Image().src = viewer.photos[near].url;
        }
    };

    viewer.step = function(delta) {
        var index = viewer_step(viewer.index, viewer.photos.length, delta);
        if (index != null)
            viewer.show(index);
    };

    viewer.open = function(photos, index) {
        viewer.photos = photos;
        opener = document.activeElement;
        root.hidden = false;
        document.body.classList.add('photo-viewer-open');
        viewer.show(index);
        close_button.focus();
    };

    viewer.close = function() {
        root.hidden = true;
        document.body.classList.remove('photo-viewer-open');
        if (opener && opener.focus)
            opener.focus();
    };

    viewer.is_open = () => !root.hidden;

    close_button.addEventListener('click', () => viewer.close());
    prev_button.addEventListener('click', () => viewer.step(-1));
    next_button.addEventListener('click', () => viewer.step(1));
    // a click beside the photo closes the viewer
    root.addEventListener('click', event => {
        if (event.target == root)
            viewer.close();
    });

    document.addEventListener('keydown', event => {
        if (!viewer.is_open())
            return;
        if (event.key == 'Escape')
            viewer.close();
        else if (event.key == 'ArrowLeft')
            viewer.step(-1);
        else if (event.key == 'ArrowRight')
            viewer.step(1);
        else
            return;
        event.preventDefault();
    });

    var touch = null;
    root.addEventListener('touchstart', event => {
        touch = event.changedTouches[0];
        touch = {x: touch.clientX, y: touch.clientY};
    }, {passive: true});
    root.addEventListener('touchend', event => {
        if (touch == null)
            return;
        var end = event.changedTouches[0];
        var dx = end.clientX - touch.x;
        var dy = end.clientY - touch.y;
        touch = null;
        // a sideways swipe: to the left shows the next photo
        if (Math.abs(dx) > SWIPE_DISTANCE && Math.abs(dx) > Math.abs(dy))
            viewer.step(dx < 0 ? 1 : -1);
    });

    return viewer;
}
