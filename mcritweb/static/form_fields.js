// What the sign-in, registration, settings and upload forms say about a field, kept in step
// with what the page shows, and the Show button of their password fields. Queued with later()
// by those pages (ADR-0021); everything binds to the document, so it holds for fields a page
// adds after it has run.
//
// aria-invalid follows the browser's own verdict, :user-invalid, which matches only once the
// user has left a field or tried to submit, so a screen reader hears "invalid" when a sighted
// user sees the red border and not before. Until then it is "false", which the templates set
// as well: left out, some screen readers take an empty required field for an invalid one. The
// red border comes with the browser's reason in words beside the field, so that colour is not
// all that says something is wrong. A field the server refused
// (templates/table/field_feedback.html) comes marked already; editing it withdraws the mark and
// the message beside it, which no longer describe what is there.

(function () {
    function isField(element) {
        return element.matches && element.matches("input, select, textarea");
    }

    // the browser's reason beside the field, under the Show button's row for a password
    function showReason(field, reason) {
        if (!field.id) {
            return;
        }
        const id = field.id + "-check";
        let message = document.getElementById(id);
        if (!message && reason) {
            message = document.createElement("div");
            message.className = "field-error";
            message.id = id;
            message.innerHTML = '<i class="fa-solid fa-triangle-exclamation" aria-hidden="true"></i> <span></span>';
            (field.closest(".password-field") || field).after(message);
        }
        if (!message) {
            return;
        }
        message.querySelector("span").textContent = reason;
        message.hidden = !reason;
        const describedBy = (field.getAttribute("aria-describedby") || "").split(" ").filter((each) => each && each !== id);
        if (reason) {
            describedBy.push(id);
        }
        if (describedBy.length) {
            field.setAttribute("aria-describedby", describedBy.join(" "));
        } else {
            field.removeAttribute("aria-describedby");
        }
    }

    function syncValidity(field) {
        const serverVerdict = field.hasAttribute("data-server-invalid");
        if (field.matches(":user-invalid")) {
            field.setAttribute("aria-invalid", "true");
        } else if (!serverVerdict) {
            field.setAttribute("aria-invalid", "false");
        }
        // the server's message says it already
        showReason(field, field.matches(":user-invalid") && !serverVerdict ? field.validationMessage : "");
    }

    function withdrawServerVerdict(field) {
        if (!field.hasAttribute("data-server-invalid")) {
            return;
        }
        field.removeAttribute("data-server-invalid");
        field.setAttribute("aria-invalid", "false");
        // the message describes every field it names; it goes with the first edit to any of them
        const describedBy = (field.getAttribute("aria-describedby") || "").split(" ");
        describedBy.filter((id) => id.endsWith("-error")).forEach(function (id) {
            const message = document.getElementById(id);
            if (message) {
                message.hidden = true;
            }
            document.querySelectorAll("[aria-describedby~='" + id + "']").forEach(function (other) {
                const rest = other.getAttribute("aria-describedby").split(" ").filter((each) => each !== id);
                if (rest.length) {
                    other.setAttribute("aria-describedby", rest.join(" "));
                } else {
                    other.removeAttribute("aria-describedby");
                }
                if (other !== field && other.hasAttribute("data-server-invalid")) {
                    other.removeAttribute("data-server-invalid");
                    other.setAttribute("aria-invalid", "false");
                }
            });
        });
    }

    document.addEventListener("input", function (event) {
        if (!isField(event.target)) {
            return;
        }
        withdrawServerVerdict(event.target);
        syncValidity(event.target);
    });
    // focus events do not bubble, so these listen in the capture phase
    document.addEventListener("blur", function (event) {
        if (isField(event.target)) {
            syncValidity(event.target);
        }
    }, true);
    // a refused submit focuses the first invalid field, which is when :user-invalid starts to match
    document.addEventListener("focus", function (event) {
        if (isField(event.target)) {
            syncValidity(event.target);
        }
    }, true);

    // Show password (templates/table/field_feedback.html, password_toggle): a password typed on
    // a phone keyboard can be checked without typing it twice.
    function showPassword(toggle, show) {
        document.getElementById(toggle.getAttribute("aria-controls")).type = show ? "text" : "password";
        toggle.setAttribute("aria-pressed", show ? "true" : "false");
    }

    document.addEventListener("click", function (event) {
        const toggle = event.target.closest && event.target.closest(".password-toggle");
        if (toggle) {
            showPassword(toggle, toggle.getAttribute("aria-pressed") !== "true");
        }
    });
    // a password manager offers to save what it finds in a password field, so the fields hide
    // what they hold again as the form is sent, before any handler of the form's own runs
    document.addEventListener("submit", function (event) {
        event.target.querySelectorAll(".password-toggle[aria-pressed='true']").forEach(function (toggle) {
            showPassword(toggle, false);
        });
    }, true);
})();
