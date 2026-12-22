// The upload form: on the query and submit pages, and in the drop overlay every other page
// carries (templates/table/submit_or_query_dropzone.html, templates/base.html). It was
// inline, in every page's HTML; submit_or_query_dropzone_js() loads it deferred now, so a
// browser fetches it once, and it runs after jQuery. What only the
// template knows - the URLs, whether the form waits for Dropzone - it writes on the form
// as data- attributes. The minhash slider's label is set from the template, so that it
// follows the slider before this has run.
//
// A radio changed before this has run changes nothing at once: the ready handler below
// then sets the fields from the radios, as it does for a page the browser restores.

function show_extended(x) {
    if (x.checked && window.jQuery) {
        $(document.getElementById("extendedFields")).slideDown();
    }
}

function hide_extended(x) {
    if (x.checked && window.jQuery) {
        $(document.getElementById("extendedFields")).slideUp();
    }
}

function show_submit(x) {
    if (x.checked && window.jQuery) {
        $(document.getElementsByClassName("submit-form-exclusive")).slideDown();
        $(document.getElementsByClassName("query-form-exclusive")).slideUp();
    }
}

function hide_submit(x) {
    if (x.checked && window.jQuery) {
        $(document.getElementsByClassName("submit-form-exclusive")).slideUp();
        $(document.getElementsByClassName("query-form-exclusive")).slideDown();
    }
}

function fill_form(data) {
    data = JSON.parse(data);
    // set dumped/unmapped/smda
    if (data["dump"]) {
        $("#dumped").click();
    } else if (data["smda"]) {
        $("#smda").click();
    } else {
        $("#unmapped").click();
    }
    // set bitness
    if (data["bitness"] == 32) {
        $("#bitness32").click();
    } else if (data["bitness"] == 64) {
        $("#bitness64").click();
    }
    // set base address
    $("#base_addr").val(data["base_addr"]);
    // set family and version
    $("#family").val(data["family"]);
    $("#version").val(data["version"]);
}

// What the server would refuse after the upload, said before it, so the chosen file and the
// typed fields stay. Null when there is nothing to say.
function isSubmitting(form) {
    return form.dataset.mode === "submit" || $("#submit_form").prop("checked");
}

// the cap on a query says nothing about adding a sample
function tooLargeToQuery(form, file) {
    const limit = form.dataset.queryLimit;
    return !isSubmitting(form) && file && limit && file.size > Number(limit) ? form.dataset.queryLimitText : null;
}

function refusalBeforeUpload(form, file) {
    const tooLarge = tooLargeToQuery(form, file);
    if (tooLarge) {
        return tooLarge;
    }
    if ($("#dumped").prop("checked")) {
        if (!/^\s*(0x)?[0-9a-f]+\s*$/i.test($("#base_addr").val())) {
            return "A dump needs its base address as a hexadecimal number, e.g. 0x400000.";
        }
        if (isSubmitting(form) && !$("#bitness32").prop("checked") && !$("#bitness64").prop("checked")) {
            return "Please select the bitness of the dump.";
        }
    }
    return null;
}

function mcritInitDropzone() {
    const myDropzone = Dropzone.forElement("#myDropzone");
    const form = document.getElementById("dropzone-additional-fields-form");

    const refusal = $("#dropzone-refusal");

    myDropzone.on("removedfile", function (file) {
        if (this.files.length == 0) {
            $("#submit-dropzone").prop("disabled", true);
        }
    });

    myDropzone.on("addedfile", function (file) {
        // ensure only one file in dropzone
        if (this.files.length > 1) {
            this.removeFile(this.files[0]);
        }

        // activate button
        $("#submit-dropzone").prop("disabled", false);
        // too large a query is said as soon as it is chosen; the rest waits for the button
        refusal.text(tooLargeToQuery(form, file) || "");

        // fill form with data derived from file name
        const filename = file.name;

        let xhr = new XMLHttpRequest();
        xhr.open("POST", form.dataset.filenameInfo);

        xhr.setRequestHeader("Accept", "application/json");
        xhr.setRequestHeader("Content-Type", "application/json");
        // a JSON body carries no form field, so the token travels as a header
        xhr.setRequestHeader("X-CSRFToken", csrfToken());

        // the route is a contributor's; a visitor's query page gets a 403 page back, which
        // is not JSON and has nothing to fill the form with
        xhr.onload = () => { if (xhr.status === 200) { fill_form(xhr.responseText); } };

        myDropzone.processQueue();
        var form_data = $('#dropzone-additional-fields-form').serializeArray();

        let data = {
            "filename": filename,
            "file_header": file.upload.header,
            // the window cut around "metadata", which a fixed prefix never reaches in an
            // .smda report - empty for anything else
            "file_metadata": file.upload.header_metadata,
            "form": form_data
        };

        xhr.send(JSON.stringify(data));
    });

    myDropzone.on('sending', function (file, xhr, formData) {
        // Append all form inputs to the formData Dropzone will POST
        $("#submit-spinner").show();
        var data = $('#dropzone-additional-fields-form').serializeArray();
        $.each(data, function (key, el) {
            formData.append(el.name, el.value);
        });
    });

    $("#submit-dropzone").click(function (e) {
        e.preventDefault();
        e.stopPropagation();
        const reason = refusalBeforeUpload(form, myDropzone.files[0]);
        refusal.text(reason || "");
        if (!reason) {
            myDropzone.processQueue();
        }
    });

    myDropzone.on('error', function (file, response) {
        location.reload();
    });

    myDropzone.on('success', function (file, response) {
        window.location.href = response;
    });
}

// The overlay's form fetches Dropzone's stylesheet and library on the first drag instead of
// with every page; the handlers above wait for it. Issue #63.
function mcritLoadDropzone(done) {
    if (window.mcritDropzoneReady) { done(); return; }
    if (window.mcritDropzoneLoading) {
        // dragover fires every few milliseconds while a file is held over the page
        if (window.mcritDropzoneLoading.indexOf(done) < 0) { window.mcritDropzoneLoading.push(done); }
        return;
    }
    const form = document.getElementById("dropzone-additional-fields-form");
    window.mcritDropzoneLoading = [done];
    if (!document.getElementById("mcrit-dropzone-css")) {
        var css = document.createElement("link");
        css.id = "mcrit-dropzone-css";
        css.rel = "stylesheet";
        css.href = form.dataset.dropzoneCss;
        // ahead of the page's own styles, where the eager pages link it: its `.dropzone` rule
        // is as specific as the zone's style and would win if it came last
        document.head.insertBefore(css, document.head.querySelector("link[rel=stylesheet], style"));
    }
    var script = document.createElement("script");
    // the project's patched build: it sends the head of the file the form is pre-filled from
    script.src = form.dataset.dropzoneJs;
    script.onerror = function () {
        // let the next drag try again
        window.mcritDropzoneLoading = null;
    };
    script.onload = function () {
        Dropzone.autoDiscover = false;
        Dropzone.options.myDropzone = window.mcritDropzoneOptions;
        var element = document.getElementById("myDropzone");
        element.classList.add("dropzone");
        if (!element.dropzone) {
            new Dropzone(element, window.mcritDropzoneOptions);
        }
        mcritInitDropzone();
        window.mcritDropzoneReady = true;
        var waiting = window.mcritDropzoneLoading;
        window.mcritDropzoneLoading = null;
        waiting.forEach(function (callback) { callback(); });
    };
    document.head.appendChild(script);
}

// A file let go anywhere but on the zone is the browser's to handle, and it opens the file in
// place of the page, or downloads it. On the overlay pages the overlay opens under the
// pointer, so a drop a little off the zone is easy to make; on the query, submit and import
// pages the zone is the content, with the rest of the page around it. A drag that carries a
// file is refused there; the zone's own handlers take it, and stop it on the zone. This file
// is loaded by every page that has a zone (the import page has no form, so the block below
// leaves it alone), which is what keeps the guard in one place.
(function () {
    function aFileBesideTheZone(e) {
        var types = (e.dataTransfer && e.dataTransfer.types) || [];
        var target = e.target.closest ? e.target.closest("#myDropzone") : null;
        return Array.prototype.indexOf.call(types, "Files") >= 0 && target === null;
    }
    window.addEventListener('dragover', function (e) {
        if (aFileBesideTheZone(e)) {
            e.preventDefault();
            e.dataTransfer.dropEffect = "none";
        }
    });
    window.addEventListener('drop', function (e) {
        if (aFileBesideTheZone(e)) {
            e.preventDefault();
        }
    });
})();

(function () {
    const form = document.getElementById("dropzone-additional-fields-form");
    if (!form) {
        return;
    }
    const handlers = {query_form: hide_submit, submit_form: show_submit, unmapped: hide_extended, dumped: show_extended, smda: show_extended};
    Object.keys(handlers).forEach(function (id) {
        const radio = document.getElementById(id);
        if (radio) {
            radio.addEventListener("change", function () { handlers[id](radio); });
        }
    });

    whenReady(function () {
        // the state the checked radios ask for, whichever way they got checked: a toggle
        // before this file had run is left to this, and a page the browser restores comes
        // back with its radios as they were. SMDA shows the fields as Dumped does. Set,
        // not slid: this can run after the page has been painted, where a slide is a
        // layout shift on the upload pages, and on every other page, whose form is in the
        // closed drop overlay, 400 ms of animation no one sees.
        if ($("#dumped").prop("checked") || $("#smda").prop("checked")) {
            $(document.getElementById("extendedFields")).show();
        }
        if ($("#submit_form").prop("checked")) {
            $(document.getElementsByClassName("submit-form-exclusive")).show();
            $(document.getElementsByClassName("query-form-exclusive")).hide();
        }
        if ($("#query_form").prop("checked")) {
            $(document.getElementsByClassName("submit-form-exclusive")).hide();
            $(document.getElementsByClassName("query-form-exclusive")).show();
        }
        if (form.dataset.lazy === undefined) {
            mcritInitDropzone();
        }
    });

    // the drop overlay
    if (!document.getElementById("submitFileModal")) {
        return;
    }
    whenReady(function () {
        function showDropModal() {
            $("#submitFileModal").modal("show");
        }
        function clearDropzone(e) {
            if (!window.Dropzone) { return; }
            const myDropzone = Dropzone.forElement("#myDropzone");
            myDropzone.removeAllFiles();
        }

        $("#submitFileModal").on("hidden.bs.modal", function () {
            clearDropzone();
        });

        // the drop overlay is on every page, but Dropzone itself (its script and
        // stylesheet) is only fetched once a file is actually dragged in - issue #63
        window.addEventListener('dragover', function (e) {
            var dt = e.dataTransfer;
            if (dt.effectAllowed == "copy" || dt.dropEffect == "copy") {
                mcritLoadDropzone(showDropModal);
            }
        });
    });
})();
