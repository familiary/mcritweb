// Issues a POST for controls that change state, so those routes never have to
// accept GET. A GET-reachable delete or role change can be fired by anything that
// makes a browser fetch a URL - an <img> tag in a mail, a link scanner, a prefetch -
// without the user ever clicking. See issue #84.
//
// Usage: put the target URL in data-post on any clickable element.
//   <button type="button" class="dropdown-item" data-post="{{ url_for(...) }}">
//
// For a control that confirms first, skip data-post and call postTo() from the
// confirmation handler instead.

// Reads the token base.html puts in <meta name="csrf-token">. Without it the POST
// this builds is indistinguishable from a forged one and the server rejects it
// with a 400. See mcritweb/csrf.py and issue #83.
function csrfToken() {
    var meta = document.querySelector('meta[name="csrf-token"]');
    return meta ? meta.getAttribute("content") : "";
}

function postTo(url) {
    var form = document.createElement("form");
    form.method = "post";
    form.action = url;

    var token = document.createElement("input");
    token.type = "hidden";
    token.name = "csrf_token";
    token.value = csrfToken();
    form.appendChild(token);

    document.body.appendChild(form);
    form.submit();
}

document.addEventListener("click", function (event) {
    var trigger = event.target.closest("[data-post]");
    if (!trigger) {
        return;
    }
    event.preventDefault();
    postTo(trigger.getAttribute("data-post"));
});

// Stops a POST form being sent twice by a second click or Enter (a promote-to-sample
// starts a backend job each time). One listener on document runs after the form's own
// handlers, so a confirm() that cancelled has set defaultPrevented and the button stays
// live. The button is disabled one tick later: a disabled submitter is left out of the
// form data only when it is disabled before the data is built, and that happens after
// this event, so name/value (the "Remove Token" button) still arrive. GET forms are
// filters and repeating them is harmless. A form whose answer is a download
// (data-keeps-page) leaves the page as it is, so its button has to stay usable.
document.addEventListener("submit", function (event) {
    var button = event.submitter;
    var form = event.target;
    if (event.defaultPrevented || !button || button.tagName !== "BUTTON") {
        return;
    }
    if (form.hasAttribute("data-keeps-page")) {
        return;
    }
    if (!form.method || form.method.toLowerCase() !== "post") {
        return;
    }
    setTimeout(function () {
        button.disabled = true;
        button.setAttribute("data-submit-disabled", "");
    }, 0);
});

// A page restored from the back/forward cache comes back with its buttons as they were
// left, i.e. disabled.
window.addEventListener("pageshow", function (event) {
    if (!event.persisted) {
        return;
    }
    document.querySelectorAll("button[data-submit-disabled]").forEach(function (button) {
        button.disabled = false;
        button.removeAttribute("data-submit-disabled");
    });
});
