// A button on a Leaflet map that goes to where the user is.

// a town or so: used when the map shows a larger area
const LOCATE_MIN_ZOOM = 13;
const LOCATE_MESSAGE_MS = 6000;

const LOCATE_ICON = '<svg viewBox="0 0 24 24" width="18" height="18" aria-hidden="true" fill="none"'
    + ' stroke="currentColor" stroke-width="2" stroke-linecap="round">'
    + '<circle cx="12" cy="12" r="6.5"/><path d="M12 2v3.5M12 18.5V22M2 12h3.5M18.5 12H22"/>'
    + '<circle cx="12" cy="12" r="2" fill="currentColor"/></svg>';

/* why there is no position; code is the browser's, 0 if it can't locate at all */
function locate_error(code, secure) {
    if (!secure)
        return 'Your location is only available over HTTPS.';
    if (code == 1)
        return 'Access to your location is blocked. Allow it in the browser\'s settings for this site.';
    if (code == 3)
        return 'Finding your location took too long. Try again.';
    return 'Your location is not available.';
}

function add_locate_control(map) {
    const control = L.control({position: 'topleft'});
    let button, message, message_timer;
    let busy = false;
    let position_layer = null;

    function set_busy(value) {
        busy = value;
        button.classList.toggle('locating', busy);
        button.setAttribute('aria-busy', busy);
    }

    function show_message(text) {
        clearTimeout(message_timer);
        message.textContent = text;
        if (text)
            message_timer = setTimeout(() => show_message(''), LOCATE_MESSAGE_MS);
    }

    control.onAdd = () => {
        const container = L.DomUtil.create('div', 'leaflet-bar locate-control');
        button = L.DomUtil.create('a', 'locate-button', container);
        button.href = '#';
        button.title = 'Go to my location';
        button.setAttribute('role', 'button');
        button.setAttribute('aria-label', button.title);
        button.innerHTML = LOCATE_ICON;
        message = L.DomUtil.create('span', 'locate-message', container);
        message.setAttribute('role', 'status');

        L.DomEvent.disableClickPropagation(container);
        L.DomEvent.on(button, 'click', event => {
            L.DomEvent.preventDefault(event);
            if (busy)
                return;
            show_message('');
            set_busy(true);
            map.locate({enableHighAccuracy: true, timeout: 15000, maximumAge: 30000});
        });
        return container;
    };

    map.on('locationfound', event => {
        set_busy(false);
        if (position_layer)
            map.removeLayer(position_layer);
        position_layer = L.layerGroup([
            L.circle(event.latlng, {radius: event.accuracy, weight: 1, fillOpacity: .12, interactive: false}),
            L.circleMarker(event.latlng, {radius: 7, color: '#fff', weight: 2, fillColor: '#0d6efd',
                                          fillOpacity: 1, interactive: false}),
        ]).addTo(map);
        map.setView(event.latlng, Math.max(map.getZoom(), LOCATE_MIN_ZOOM));
    });

    map.on('locationerror', event => {
        set_busy(false);
        show_message(locate_error(event.code, window.isSecureContext));
    });

    return control.addTo(map);
}
