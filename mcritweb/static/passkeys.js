// Passkeys (#391): the login page's "Sign in with a passkey" button and the settings page's
// "Add a passkey" form, each with a "Use a phone (QR code)" twin. They are hidden in the
// markup and shown here only when the browser can use passkeys at all
// (window.PublicKeyCredential); the server leaves them out of the page while passkeys are off.
//
// Each is two POSTs to views/passkeys.py, with the CSRF token as a header: the first answers
// the options for navigator.credentials, the second takes what the authenticator made of
// them. Their binary fields travel as base64url, converted here by hand. On success the
// answer names the page to go to, where a flash says what happened.
//
// Deferred from the two pages' style blocks, so it runs after post_action.js (csrfToken()),
// which base.html defers above that block. It needs neither jQuery nor Bootstrap.

(function () {
    var FAILED = "Something went wrong. Reload the page and try again.";

    function toBuffer(base64url) {
        var base64 = base64url.replace(/-/g, "+").replace(/_/g, "/");
        while (base64.length % 4) {
            base64 += "=";
        }
        var binary = atob(base64);
        var bytes = new Uint8Array(binary.length);
        for (var i = 0; i < binary.length; i++) {
            bytes[i] = binary.charCodeAt(i);
        }
        return bytes.buffer;
    }

    function toBase64url(buffer) {
        var bytes = new Uint8Array(buffer);
        var binary = "";
        for (var i = 0; i < bytes.length; i++) {
            binary += String.fromCharCode(bytes[i]);
        }
        return btoa(binary).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
    }

    // a FormData body for the first POST, a JSON one for the second; the answer is always
    // JSON, and a session that has ended is sent to /login, which is a page of HTML
    function post(url, body) {
        var headers = {"X-CSRFToken": csrfToken(), "Accept": "application/json"};
        if (!(body instanceof FormData)) {
            headers["Content-Type"] = "application/json";
            body = JSON.stringify(body);
        }
        return fetch(url, {method: "POST", credentials: "same-origin", cache: "no-store", headers: headers, body: body})
            .then(function (response) {
                var type = response.headers.get("Content-Type") || "";
                if (response.redirected || type.indexOf("application/json") !== 0) {
                    throw new Error(FAILED);
                }
                return response.json().then(function (answer) {
                    if (!response.ok) {
                        throw new Error(answer && answer.error ? answer.error : FAILED);
                    }
                    return answer;
                });
            });
    }

    function descriptors(list) {
        (list || []).forEach(function (descriptor) {
            descriptor.id = toBuffer(descriptor.id);
        });
    }

    function attestation(credential) {
        var response = credential.response;
        return {
            id: credential.id,
            rawId: toBase64url(credential.rawId),
            type: credential.type,
            authenticatorAttachment: credential.authenticatorAttachment || null,
            clientExtensionResults: credential.getClientExtensionResults(),
            response: {
                clientDataJSON: toBase64url(response.clientDataJSON),
                attestationObject: toBase64url(response.attestationObject),
                transports: response.getTransports ? response.getTransports() : []
            }
        };
    }

    function assertion(credential) {
        var response = credential.response;
        return {
            id: credential.id,
            rawId: toBase64url(credential.rawId),
            type: credential.type,
            authenticatorAttachment: credential.authenticatorAttachment || null,
            clientExtensionResults: credential.getClientExtensionResults(),
            response: {
                clientDataJSON: toBase64url(response.clientDataJSON),
                authenticatorData: toBase64url(response.authenticatorData),
                signature: toBase64url(response.signature),
                userHandle: response.userHandle ? toBase64url(response.userHandle) : null
            }
        };
    }

    // a cancelled or timed-out prompt is the browser's NotAllowedError, which says nothing
    // useful to a person; anything else from our side carries the server's own words
    function say(status, error) {
        status.textContent = error && error.name === "NotAllowedError"
            ? "No passkey was used. Try again, or use your password."
            : (error && error.message) || FAILED;
    }

    // the buttons marked data-hint="hybrid" ask for the QR code a phone scans; the request
    // says so, and the server adds the WebAuthn hint. Every button disables while one runs
    function withHint(data, button) {
        if (button && button.getAttribute("data-hint")) {
            data.append("hint", button.getAttribute("data-hint"));
        }
        return data;
    }

    function setDisabled(buttons, disabled) {
        buttons.forEach(function (button) {
            button.disabled = disabled;
        });
    }

    function signIn(container) {
        var buttons = Array.prototype.slice.call(container.querySelectorAll("button"));
        var status = container.querySelector("[role=status]");
        buttons.forEach(function (button) {
            button.addEventListener("click", function () {
                setDisabled(buttons, true);
                status.textContent = "";
                post(container.getAttribute("data-options"), withHint(new FormData(), button)).then(function (options) {
                    options.challenge = toBuffer(options.challenge);
                    descriptors(options.allowCredentials);
                    return navigator.credentials.get({publicKey: options});
                }).then(function (credential) {
                    return post(container.getAttribute("data-verify"), {credential: assertion(credential)});
                }).then(function (answer) {
                    window.location.assign(answer.redirect);
                }).catch(function (error) {
                    say(status, error);
                    setDisabled(buttons, false);
                });
            });
        });
    }

    function add(form) {
        var buttons = Array.prototype.slice.call(form.querySelectorAll("button[type=submit]"));
        var status = form.querySelector("[role=status]");
        form.addEventListener("submit", function (event) {
            event.preventDefault();
            setDisabled(buttons, true);
            status.textContent = "";
            var name = form.elements.namedItem("name").value;
            post(form.getAttribute("action"), withHint(new FormData(form), event.submitter)).then(function (options) {
                form.elements.namedItem("password").value = "";
                options.challenge = toBuffer(options.challenge);
                options.user.id = toBuffer(options.user.id);
                descriptors(options.excludeCredentials);
                return navigator.credentials.create({publicKey: options});
            }).then(function (credential) {
                return post(form.getAttribute("data-verify"), {credential: attestation(credential), name: name});
            }).then(function (answer) {
                window.location.assign(answer.redirect);
            }).catch(function (error) {
                say(status, error);
                setDisabled(buttons, false);
            });
        });
    }

    // the phone buttons, unless the browser says it cannot reach a phone. One that cannot
    // tell (no getClientCapabilities) gets them: it ignores the hint, and its own prompt
    // still offers a phone where it can
    function showPhoneButtons() {
        var show = function () {
            Array.prototype.forEach.call(document.querySelectorAll("#passkey-sign-in [data-hint], #passkey-add [data-hint]"),
                function (button) {
                    button.hidden = false;
                });
        };
        if (typeof PublicKeyCredential.getClientCapabilities !== "function") {
            show();
            return;
        }
        PublicKeyCredential.getClientCapabilities().then(function (capabilities) {
            if (!capabilities || capabilities.hybridTransport !== false) {
                show();
            }
        }, show);
    }

    if (!window.PublicKeyCredential || !navigator.credentials) {
        return;
    }
    var unsupported = document.getElementById("passkey-unsupported");
    if (unsupported) {
        unsupported.hidden = true;
    }
    var container = document.getElementById("passkey-sign-in");
    if (container) {
        signIn(container);
        container.hidden = false;
    }
    var form = document.getElementById("passkey-add");
    if (form) {
        add(form);
        form.hidden = false;
    }
    showPhoneButtons();
})();
