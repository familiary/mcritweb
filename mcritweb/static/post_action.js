// Issues a POST for controls that change state, so those routes never have to
// accept GET. A GET-reachable delete or role change can be fired by anything that
// makes a browser fetch a URL - an <img> tag in a mail, a link scanner, a prefetch -
// without the user ever clicking. See issue #84.
//
// Usage: put the target URL in data-post on any clickable element.
//   <button type="button" class="dropdown-item" data-post="{{ url_for(...) }}">
//
// To confirm first, add data-confirm="Question?" next to data-post (see below). For
// anything more custom, call postTo() from your own handler instead.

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

// A control with data-confirm="question" asks first, in the shared <dialog
// id="confirm-dialog"> of base.html. Cancel is focused on opening, so a stray Enter
// cancels. Only Confirm posts.
var pendingConfirmUrl = null;

function askThenPost(url, question) {
    var dialog = document.getElementById("confirm-dialog");
    if (!dialog || typeof dialog.showModal !== "function") {
        // no <dialog>: fall back to the browser's own prompt rather than posting unasked
        if (window.confirm(question)) {
            postTo(url);
        }
        return;
    }
    pendingConfirmUrl = url;
    document.getElementById("confirm-dialog-message").textContent = question;
    dialog.showModal();
}

document.addEventListener("click", function (event) {
    var confirmButton = event.target.closest("#confirm-dialog-ok");
    if (confirmButton) {
        var url = pendingConfirmUrl;
        pendingConfirmUrl = null;
        document.getElementById("confirm-dialog").close();
        if (url) {
            postTo(url);
        }
        return;
    }
    var cancelButton = event.target.closest("#confirm-dialog-cancel");
    if (cancelButton) {
        pendingConfirmUrl = null;
        document.getElementById("confirm-dialog").close();
        return;
    }
    var trigger = event.target.closest("[data-post]");
    if (!trigger) {
        return;
    }
    event.preventDefault();
    var question = trigger.getAttribute("data-confirm");
    if (question) {
        askThenPost(trigger.getAttribute("data-post"), question);
    } else {
        postTo(trigger.getAttribute("data-post"));
    }
});

// Escape closes the dialog without a click on Cancel; forget what it was asked about.
document.addEventListener("close", function (event) {
    if (event.target && event.target.id === "confirm-dialog") {
        pendingConfirmUrl = null;
    }
}, true);
