// A data table scrolls sideways in its .table-scroll box below 75em (style.css), and a
// box that scrolls one way clips the other: the Analyze menu of a sample's row, and the
// actions of a user's, were cut off at the bottom of a short table, with a scrollbar in the
// box to reach the rest. Placed with position: fixed, a menu is clipped by nothing but the
// window. Bootstrap reads that from the dropdown's options, which it takes when it creates
// the dropdown on the first press, so the dropdown is created here first, in the capture
// phase, before Bootstrap's own handler sees the press. Delegated from the document, so
// that the rows a live search swaps in (live_search.js) are covered as well. A press
// before Bootstrap is there is held by base.html and made again once it is.
(function () {
  "use strict";

  function fixedStrategy(config) {
    return Object.assign({}, config, { strategy: "fixed" });
  }

  document.addEventListener("click", function (event) {
    var toggle = event.target.closest && event.target.closest('.table-scroll [data-bs-toggle="dropdown"]');
    if (toggle && window.bootstrap) {
      bootstrap.Dropdown.getOrCreateInstance(toggle, { popperConfig: fixedStrategy });
    }
  }, true);

  // A box that scrolls says so. It fades at each edge with more table beyond it, by the
  // scrolls-start and scrolls-end classes set here (style.css), and it becomes a named
  // region in the tab order, so that a keyboard can scroll it and a screen reader says what
  // it holds. Only while it scrolls: on a wide screen, where the table fits, a tab stop
  // would do nothing. The name is the table's caption, else the shown heading above the box;
  // a cross compare matrix's pane is named by the tab that shows it.
  var BOXES = ".table-scroll, .cross-pane-body";

  function nameOf(box) {
    var pane = box.closest("[aria-labelledby]");
    var tab = pane && document.getElementById(pane.getAttribute("aria-labelledby"));
    if (box.matches(".cross-pane-body") && tab) {
      return tab.textContent.replace(/\s+/g, " ").trim() + " matrix";
    }
    var caption = box.querySelector(":scope > table > caption");
    var headings = document.querySelectorAll("h1, h2, h3, h4, h5, h6");
    var heading = null;
    for (var i = 0; i < headings.length; i++) {
      // not one in a closed dialog
      var shown = headings[i].getClientRects().length > 0;
      if (shown && headings[i].compareDocumentPosition(box) & Node.DOCUMENT_POSITION_FOLLOWING) {
        heading = headings[i];
      }
    }
    var name = (caption || heading || { textContent: "Table" }).textContent;
    return name.replace(/\s+/g, " ").trim() || "Table";
  }

  function update(box) {
    var end = box.scrollWidth - box.clientWidth;
    // from 75em the box does not scroll (style.css), and what overflows it is not its to show
    var scrolls = end > 1 && getComputedStyle(box).overflowX !== "visible";
    box.classList.toggle("scrolls-start", scrolls && box.scrollLeft > 1);
    box.classList.toggle("scrolls-end", scrolls && box.scrollLeft < end - 1);
    if (scrolls && !box.hasAttribute("tabindex")) {
      box.setAttribute("tabindex", "0");
      box.setAttribute("role", "region");
      box.setAttribute("aria-label", nameOf(box));
    } else if (!scrolls && box.hasAttribute("tabindex")) {
      box.removeAttribute("tabindex");
      box.removeAttribute("role");
      box.removeAttribute("aria-label");
    }
  }

  // the table as well as the box: a deferred table (.table-deferred) takes its width only
  // once it is laid out, and the box does not change size when it does
  var sizes = new ResizeObserver(function (entries) {
    entries.forEach(function (entry) {
      var box = entry.target.closest(BOXES);
      if (box) {
        update(box);
      }
    });
  });

  function watch(node) {
    var boxes = Array.from(node.querySelectorAll(BOXES));
    // a box itself, or the table a pane is filled with on its first show
    var own = node.closest(BOXES);
    if (own) {
      boxes.push(own);
    }
    boxes.forEach(function (box) {
      var table = box.querySelector(":scope > table");
      sizes.observe(box);
      if (table) {
        sizes.observe(table);
      }
    });
  }

  document.addEventListener("scroll", function (event) {
    if (event.target.classList && event.target.matches && event.target.matches(BOXES)) {
      update(event.target);
    }
  }, { capture: true, passive: true });
  watch(document.documentElement);
  // the tables a live search swaps in (live_search.js)
  new MutationObserver(function (records) {
    records.forEach(function (record) {
      record.addedNodes.forEach(function (node) {
        if (node.nodeType === Node.ELEMENT_NODE) {
          watch(node);
        }
      });
    });
  }).observe(document.body, { childList: true, subtree: true });
})();
