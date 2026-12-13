// The photo grid (Masonry) of the activity and search pages. It needs
// masonry.pkgd.js and imagesloaded.pkgd.js.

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
// link(photo), if given, returns {href, title} for a link around the photo.
function fill_photo_grid(grid, photos, link) {
    var fragment = document.createDocumentFragment();

    for (let photo of photos) {
        var elem = document.createElement('div');
        elem.className = photo_item_class(photo.size);

        var img = document.createElement('img');
        img.src = photo.url;
        img.alt = photo.caption || '';

        var target = link ? link(photo) : null;
        if (target) {
            var a = document.createElement('a');
            a.href = target.href;
            a.title = target.title;
            a.appendChild(img);
            elem.appendChild(a);
        } else {
            elem.appendChild(img);
        }
        fragment.appendChild(elem);
    }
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
