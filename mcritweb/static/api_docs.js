// The API reference's page script (#448): the filter, the "Use my API token" button and
// the "Try it" forms. The page reads the same without it; all three are `hidden` in the
// markup and shown from here.
//
// The token is fetched only when the button is pressed, from admin.show_apitoken (a POST
// with the CSRF token, as show_apitoken.js does), kept in this closure and nowhere else:
// not in storage, not in the page. It is sent only to this origin's /api, as the apitoken
// header, by a request this script builds from the operation's own path in the document:
// each parameter is encoded into its place, and the result has to stay under /api. What
// a request answers is shown with textContent, never as markup, and any API token in it blanked. Whatever the forms allow,
// the /api router checks the token's role again; a disabled form is a convenience.
//
// Deferred from api_docs.html's style block, so it runs after post_action.js, which base.html
// defers above that block. It needs neither jQuery nor Bootstrap.

(function () {
    "use strict";
    var root = document.querySelector("[data-api-docs]");
    if (!root) {
        return;
    }
    var server = root.getAttribute("data-server");
    var token = null;
    // the largest answer shown whole; a bigger one is cut, it can be fetched with curl
    var SHOWN = 200000;

    // --- the filter ----------------------------------------------------------------------

    var filterBox = root.querySelector(".api-filter");
    var filter = document.getElementById("api-filter");
    var filterStatus = root.querySelector("[data-api-filter-status]");
    var operations = Array.prototype.slice.call(root.querySelectorAll(".api-op"));
    var groups = Array.prototype.slice.call(root.querySelectorAll(".api-group"));
    var navItems = {};
    Array.prototype.forEach.call(root.querySelectorAll("[data-api-op]"), function (item) {
        navItems[item.getAttribute("data-api-op")] = item;
    });

    function applyFilter() {
        var words = filter.value.toLowerCase().split(/\s+/).filter(Boolean);
        var shown = 0;
        operations.forEach(function (operation) {
            var text = operation.getAttribute("data-api-filter");
            var match = words.every(function (word) { return text.indexOf(word) !== -1; });
            operation.hidden = !match;
            if (navItems[operation.id]) {
                navItems[operation.id].hidden = !match;
            }
            shown += match ? 1 : 0;
        });
        groups.forEach(function (group) {
            var empty = !group.querySelector(".api-op:not([hidden])");
            group.hidden = empty;
            var item = root.querySelector('[data-api-group="' + group.id + '"]');
            if (item) {
                item.hidden = empty;
            }
        });
        filterStatus.textContent = words.length ? shown + " of " + operations.length + " operations" : "";
    }

    if (filter) {
        filterBox.hidden = false;
        filter.addEventListener("input", applyFilter);
    }

    // --- copying a snippet ---------------------------------------------------------------

    if (navigator.clipboard) {
        Array.prototype.forEach.call(root.querySelectorAll(".api-op > pre.api-snippet"), function (pre) {
            var button = document.createElement("button");
            button.type = "button";
            button.className = "btn btn-light btn-sm api-copy";
            button.textContent = "Copy";
            button.addEventListener("click", function () {
                navigator.clipboard.writeText(pre.querySelector("code").textContent).then(function () {
                    button.textContent = "Copied";
                }, function () {
                    button.textContent = "Not copied";
                });
                setTimeout(function () { button.textContent = "Copy"; }, 2000);
            });
            pre.insertBefore(button, pre.firstChild);
        });
    }

    // --- the token -----------------------------------------------------------------------

    var tokenBox = root.querySelector(".api-token");
    var tokenButton = root.querySelector("[data-api-token]");
    var tokenStatus = root.querySelector("[data-api-token-status]");

    function fetchToken() {
        tokenButton.disabled = true;
        return fetch(root.getAttribute("data-show-apitoken"), {
            method: "POST",
            credentials: "same-origin",
            cache: "no-store",
            headers: {"X-CSRFToken": csrfToken(), "Accept": "application/json"}
        }).then(function (response) {
            // an ended session is sent to /login, which the fetch follows to a page of HTML
            var type = response.headers.get("Content-Type") || "";
            if (!response.ok || response.redirected || type.indexOf("application/json") !== 0) {
                throw new Error("no token in the answer");
            }
            return response.json();
        }).then(function (answer) {
            if (!answer || typeof answer.apitoken !== "string" || !answer.apitoken) {
                throw new Error("no token in the answer");
            }
            token = answer.apitoken;
            tokenButton.hidden = true;
            tokenStatus.textContent = "Your API token is in use on this page until you leave it. It is not stored.";
        }).catch(function () {
            token = null;
            tokenButton.disabled = false;
            tokenStatus.textContent = "Could not load your API token. Reload the page and try again; if it fails again, sign in again.";
        });
    }

    if (tokenBox) {
        tokenBox.hidden = false;
        tokenButton.addEventListener("click", fetchToken);
    }
    // a page kept in the back/forward cache comes back without it
    window.addEventListener("pagehide", function () {
        token = null;
        if (tokenBox) {
            tokenButton.hidden = false;
            tokenButton.disabled = false;
            tokenStatus.textContent = "";
        }
    });

    // --- "Try it" ------------------------------------------------------------------------

    // The URL of an operation: its path from the document with every {parameter} replaced
    // by the encoded value, and the query parameters that have one. Null, with the reason
    // in `problem`, for anything that would not be a request to an /api operation.
    function requestUrl(form, problem) {
        var path = form.getAttribute("data-path");
        var query = new URLSearchParams();
        var inputs = form.querySelectorAll("input[data-in]");
        for (var i = 0; i < inputs.length; i++) {
            var input = inputs[i];
            var value = input.value.trim();
            if (input.getAttribute("data-in") === "path") {
                // "." and ".." are not encoded by encodeURIComponent, and the URL parser
                // would resolve them into another operation's path
                if (!value || value === "." || value === "..") {
                    problem.text = "Fill in " + input.name + ".";
                    input.focus();
                    return null;
                }
                path = path.split("{" + input.name + "}").join(encodeURIComponent(value));
            } else if (value) {
                query.append(input.name, value);
            } else if (input.required) {
                problem.text = "Fill in " + input.name + ".";
                input.focus();
                return null;
            }
        }
        if (/[{}]/.test(path)) {
            problem.text = "This path has a parameter the form does not know.";
            return null;
        }
        var url = new URL(server + path + (query.toString() ? "?" + query.toString() : ""), window.location.origin);
        if (url.origin !== window.location.origin || url.pathname.indexOf(server + "/") !== 0) {
            problem.text = "That is not a request to this server's API.";
            return null;
        }
        return url;
    }

    function show(form, line, text) {
        var result = form.querySelector(".api-result");
        result.hidden = false;
        result.querySelector(".api-result-status").textContent = line;
        result.querySelector(".api-result-body").textContent = text;
    }

    // a job's id, put into the form of GET /jobs/{job_id}/result, whose answer is the job's
    function offerResult(form, text) {
        var target = document.getElementById(root.getAttribute("data-result-operation") || "");
        var input = target && target.querySelector('input[data-in="path"][name="job_id"]');
        var answer;
        try {
            answer = JSON.parse(text);
        } catch (error) {
            return "";
        }
        var jobId = answer && answer.data;
        if (!input || typeof jobId !== "string" || !/^[0-9a-fA-F]{24}$/.test(jobId)) {
            return "";
        }
        input.value = jobId;
        return " The job id is filled in to GET /jobs/{job_id}/result below.";
    }

    function readable(response, text) {
        var type = response.headers.get("Content-Type") || "";
        if (type.indexOf("json") !== -1) {
            try {
                return JSON.stringify(JSON.parse(text), withoutTokens, 2);
            } catch (error) {
                return text;
            }
        }
        return text;
    }

    // the answer, with every API token in it blanked: the page never shows one
    function withoutTokens(key, value) {
        return key === "apitoken" && typeof value === "string" ? "(not shown here; your token is on Settings)" : value;
    }

    function forgetToken(message) {
        token = null;
        if (tokenBox) {
            tokenButton.hidden = false;
            tokenButton.disabled = false;
            tokenStatus.textContent = message;
        }
    }

    function perform(form, url) {
        var status = form.querySelector(".api-try-status");
        var method = form.getAttribute("data-method");
        var headers = {"Accept": "application/json"};
        if (token && !form.hasAttribute("data-public")) {
            headers.apitoken = token;
        }
        var body;
        var field = form.querySelector("[data-body]");
        if (field) {
            headers["Content-Type"] = form.getAttribute("data-body-type");
            body = field.type === "file" ? field.files[0] : field.value;
        }
        var button = form.querySelector("[data-api-send]");
        button.disabled = true;
        status.textContent = "Sending…";
        var started = performance.now();
        fetch(url.href, {
            method: method,
            headers: headers,
            body: body,
            // the token is the credential; the session cookie stays out of it
            credentials: "omit",
            cache: "no-store",
            redirect: "error"
        }).then(function (response) {
            return response.text().then(function (text) {
                var took = Math.round(performance.now() - started);
                // made readable, and its tokens blanked, before it is cut
                var shown = readable(response, text);
                if (shown.length > SHOWN) {
                    shown = shown.slice(0, SHOWN) + "\n… cut at " + SHOWN + " characters of " + shown.length;
                }
                // the token in use no longer works once it is rotated, revoked or its
                // password changed
                if (response.ok && form.hasAttribute("data-ends-token")) {
                    forgetToken("Your API token was replaced. Press “Use my API token” to use the new one.");
                }
                show(form, response.status + " " + response.statusText + " · " + took + " ms · " + method + " " + url.pathname + url.search, shown);
                status.textContent = "Answered " + response.status + "." + (form.hasAttribute("data-job") && response.ok ? offerResult(form, text) : "");
            });
        }).catch(function (error) {
            show(form, "No answer", String(error && error.message || error));
            status.textContent = "The request failed.";
        }).then(function () {
            button.disabled = false;
        });
    }

    var dialog = root.querySelector(".api-confirm");

    function send(form) {
        var status = form.querySelector(".api-try-status");
        var problem = {text: ""};
        var url = requestUrl(form, problem);
        if (!url) {
            status.textContent = problem.text;
            return;
        }
        if (!token && !form.hasAttribute("data-public")) {
            status.textContent = tokenBox
                ? "Press “Use my API token” at the top of the page first."
                : "Your account has no API token this page can use.";
            return;
        }
        // a write, a deletion or a job is sent only once the dialog says so
        if (!form.hasAttribute("data-confirm")) {
            perform(form, url);
            return;
        }
        dialog.querySelector("[data-api-confirm-text]").textContent = form.getAttribute("data-method") + " "
            + url.pathname + url.search + " " + form.getAttribute("data-confirm") + " on the server.";
        // Escape leaves the value as it is, so it has to start as "not sent"
        dialog.returnValue = "";
        dialog.onclose = function () {
            dialog.onclose = null;
            if (dialog.returnValue === "send") {
                perform(form, url);
            } else {
                status.textContent = "Not sent.";
            }
        };
        dialog.showModal();
    }

    Array.prototype.forEach.call(root.querySelectorAll(".api-try"), function (details) {
        details.hidden = false;
        var form = details.querySelector("form");
        form.addEventListener("submit", function (event) {
            event.preventDefault();
            if (!form.querySelector("fieldset").disabled) {
                send(form);
            }
        });
    });
})();
