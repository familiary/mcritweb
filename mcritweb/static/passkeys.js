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
// On the login page it also offers passkeys in the username field's autofill (conditional
// mediation), where the browser can: a request that waits, with its own options, until a
// passkey is picked there. A browser runs one WebAuthn request at a time, so a button aborts
// it before starting its own, and it starts again if the button's does not sign in.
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

    // a sign-in: the options, the browser's request with them added to `request`, and the
    // answer posted back. `seen` is told the options first
    function getPasskey(container, data, request, seen) {
        return post(container.getAttribute("data-options"), data).then(function (options) {
            if (seen) {
                seen(options);
            }
            options.challenge = toBuffer(options.challenge);
            descriptors(options.allowCredentials);
            request.publicKey = options;
            return navigator.credentials.get(request);
        }).then(function (credential) {
            return post(container.getAttribute("data-verify"), {credential: assertion(credential)});
        }).then(function (answer) {
            window.location.assign(answer.redirect);
        });
    }

    function signIn(container) {
        var buttons = Array.prototype.slice.call(container.querySelectorAll("button"));
        var status = container.querySelector("[role=status]");
        var autofill = autofillSignIn(container, status);
        buttons.forEach(function (button) {
            button.addEventListener("click", function () {
                autofill.stop();
                setDisabled(buttons, true);
                status.textContent = "";
                getPasskey(container, withHint(new FormData(), button), {}).catch(function (error) {
                    say(status, error);
                    setDisabled(buttons, false);
                    autofill.start();
                });
            });
        });
        autofill.start();
    }

    // passkeys in the autofill of the username field (autocomplete="username webauthn"), where
    // the browser offers that. The request has a challenge of its own, which a button's does
    // not replace, and one left waiting starts afresh before its challenge expires. Being
    // aborted, or no passkey being picked, is no news; anything else is said, and the buttons
    // stay
    function autofillSignIn(container, status) {
        var controller = null;
        var renew = null;
        var autofill = {
            stop: function () {
                clearTimeout(renew);
                if (controller) {
                    controller.abort();
                    controller = null;
                }
            },
            start: function () {
                autofill.stop();
                if (typeof PublicKeyCredential.isConditionalMediationAvailable !== "function") {
                    return;
                }
                var mine = controller = new AbortController();
                PublicKeyCredential.isConditionalMediationAvailable().then(function (available) {
                    if (!available || mine.signal.aborted) {
                        return;
                    }
                    return getPasskey(container, new FormData(), {mediation: "conditional", signal: mine.signal},
                        function (options) {
                            if (!mine.signal.aborted) {
                                renew = setTimeout(autofill.start, Math.max(10000, (options.timeout || 120000) - 10000));
                            }
                        });
                }).catch(function (error) {
                    if (error && (error.name === "AbortError" || error.name === "NotAllowedError")) {
                        return;
                    }
                    say(status, error);
                });
            }
        };
        return autofill;
    }

    function add(form) {
        var buttons = Array.prototype.slice.call(form.querySelectorAll("button[type=submit]"));
        var status = form.querySelector("[role=status]");
        form.addEventListener("submit", function (event) {
            event.preventDefault();
            setDisabled(buttons, true);
            status.textContent = "";
            var name = form.elements.namedItem("name").value;
            // asked for again with the answer, so that a copy of the session cookie cannot
            // finish this registration with a passkey of its own
            var password = form.elements.namedItem("password").value;
            post(form.getAttribute("action"), withHint(new FormData(form), event.submitter)).then(function (options) {
                form.elements.namedItem("password").value = "";
                options.challenge = toBuffer(options.challenge);
                options.user.id = toBuffer(options.user.id);
                descriptors(options.excludeCredentials);
                return navigator.credentials.create({publicKey: options});
            }).then(function (credential) {
                return post(form.getAttribute("data-verify"), {credential: attestation(credential), name: name, password: password});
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

    // Whether the page was opened at the address passkeys are bound to (PASSKEY_ORIGIN). At
    // another one, an IP address for instance, the browser refuses every request, the one for
    // the autofill as soon as the page loads, so nothing is offered there
    function isHome(element) {
        return element.getAttribute("data-origin") === window.location.origin;
    }

    // /settings#passkeys, where a password change points, opens the Passkeys tab. Bootstrap,
    // deferred after this script, has its click handling in place by DOMContentLoaded
    if (window.location.hash === "#passkeys") {
        document.addEventListener("DOMContentLoaded", function () {
            var tab = document.getElementById("pills-passkeys-tab");
            if (tab) {
                tab.click();
            }
        });
    }

    if (!window.PublicKeyCredential || !navigator.credentials) {
        return;
    }
    var unsupported = document.getElementById("passkey-unsupported");
    if (unsupported) {
        unsupported.hidden = true;
    }
    var container = document.getElementById("passkey-sign-in");
    if (container && isHome(container)) {
        signIn(container);
        container.hidden = false;
    }
    var form = document.getElementById("passkey-add");
    if (form && !isHome(form)) {
        unsupported.textContent = "Passkeys only work at " + form.getAttribute("data-origin") + ", and this page was opened at another address.";
        unsupported.hidden = false;
    } else if (form) {
        add(form);
        form.hidden = false;
    }
    showPhoneButtons();
})();
