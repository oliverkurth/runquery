// Shows how far activities are fetched from Strava, and lets the user
// fetch more. Needs functions.js.
//
// sync_widget(element_id, login_page, on_done) fills the element, and
// calls on_done() when a fetch has finished, so the page can show the new
// activities: one that runs when the page opens, one started here, or one
// started by something else, like a search: call .watch() after that.

function sync_widget(element_id, login_page, on_done) {
    var widget = {};
    var timer = null;
    // whether the last status had a fetch running: a fetch that is running
    // when the page opens is followed, too
    var was_running = false;

    function element() {
        return document.getElementById(element_id);
    }

    function time_of(seconds) {
        return new Date(seconds * 1000).toLocaleTimeString([], {hour: '2-digit', minute: '2-digit'});
    }

    function render(s) {
        var text = '';
        var buttons = [];
        var job = s.job;
        if (job && !job.error) {
            if (job.kind == 'resync') {
                text = 'Loading all your activities again: ' + job.done + ' so far';
            } else {
                text = 'Loading activities from Strava: ' + s.count + ' loaded';
                if (job.kind == 'older' && job.count) {
                    text += ', ' + job.done + ' of ' + job.count + ' more';
                } else if (job.done) {
                    text += ', ' + job.done + ' new';
                }
            }
            text += '...';
            if (s.paused_until) {
                text += ' Paused for Strava\'s rate limits until ' + time_of(s.paused_until) + '.';
            }
            buttons.push(['Cancel', 'cancel']);
        } else {
            if (job && job.error) {
                text = 'Loading activities failed: ' + job.error + '. ';
                buttons.push(['Dismiss', 'cancel']);
            }
            if (s.reached_end) {
                if (s.count == 0) {
                    text += 'No activities found on Strava.';
                } else {
                    text += 'All ' + s.count + ' activities loaded.';
                }
            } else if (s.count == 0) {
                text += 'No activities loaded yet.';
            } else {
                text += 'Showing your ' + s.count + ' most recent activities, back to ' + s.oldest + '.';
            }
            if (!s.reached_end) {
                buttons.push(['Load ' + s.batch_size + ' more', 'more']);
                buttons.push(['Load all', 'all']);
            }
        }

        var html = escape_html(text);
        for (var b of buttons) {
            var style = (b[1] == 'cancel') ? 'btn-outline-secondary' : 'btn-outline-primary';
            html += ' <button type="button" class="btn btn-sm ' + style + '" data-action="' + b[1] + '">' + escape_html(b[0]) + '</button>';
        }
        element().innerHTML = html;
        for (var button of element().querySelectorAll('button')) {
            button.onclick = on_button;
        }
        widget.batch_size = s.batch_size;
    }

    function on_button(e) {
        var action = e.target.getAttribute('data-action');
        if (action == 'cancel') {
            async_post_json('/api/sync_cancel', {}, on_status, null);
        } else if (action == 'more') {
            async_post_json('/api/sync', {'kind': 'older', 'count': widget.batch_size}, on_status, null);
        } else if (action == 'all') {
            async_post_json('/api/sync', {'kind': 'older'}, on_status, null);
        }
    }

    function on_status(status, s, data) {
        if (status == 401) {
            window.location.href = '/login?page=' + encodeURIComponent(login_page);
            return;
        }
        if (status != 200) {
            element().innerHTML = escape_html('Error ' + status);
            return;
        }
        render(s);
        var running = s.job && !s.job.error;
        if (was_running && !running && on_done) {
            on_done();
        }
        was_running = running;
        clearTimeout(timer);
        if (running) {
            timer = setTimeout(widget.update, 3000);
        }
    }

    widget.update = function() {
        async_request('/api/sync_status', on_status, null);
    };

    // something may have queued a fetch: follow it
    widget.watch = function() {
        was_running = true;
        widget.update();
    };

    // start a fetch: kind and count as /api/sync takes them
    widget.start = function(kind, count) {
        async_post_json('/api/sync', {'kind': kind, 'count': count}, on_status, null);
    };

    widget.update();
    return widget;
}
