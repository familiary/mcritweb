// Zoom and pan for the control flow graphs without a mouse (#383). Each graph is panned and
// zoomed by its d3 zoom behaviour, from a drag, the wheel or a pinch; this drives that same
// behaviour from the toolbar's buttons and from the keyboard on the focused graph, so whatever
// listens to it - function_compare.js mirrors one graph onto the other - follows as for the
// mouse. Needs d3 v3.
//
// A graph is a view: {svg, zoom, fit, label}, its d3 selection, its zoom behaviour, a function
// that fits it to its pane again, and what it is called. Only a drawn graph is a tab stop.

var GraphNavigation = (function () {
  var ZOOM_STEP = 1.25;
  var PAN_STEP = 60;

  // Zooms by `factor` around the middle of the pane, as the wheel zooms around the pointer.
  function zoomBy(view, factor) {
    var extent = view.zoom.scaleExtent();
    var scale = view.zoom.scale();
    var next = Math.max(extent[0], Math.min(extent[1], scale * factor));
    var bounds = view.svg.node().getBoundingClientRect();
    var centre = [bounds.width / 2, bounds.height / 2];
    var translate = view.zoom.translate();
    var k = next / scale;
    view.zoom
      .scale(next)
      .translate([centre[0] - (centre[0] - translate[0]) * k, centre[1] - (centre[1] - translate[1]) * k])
      .event(view.svg);
  }

  // Moves the graph by `dx`, `dy` screen pixels.
  function panBy(view, dx, dy) {
    var translate = view.zoom.translate();
    view.zoom.translate([translate[0] + dx, translate[1] + dy]).event(view.svg);
  }

  function zoomIn(view) {
    zoomBy(view, ZOOM_STEP);
  }

  function zoomOut(view) {
    zoomBy(view, 1 / ZOOM_STEP);
  }

  // The arrow keys move the view, as on a map: Left shows what is left of it.
  var KEYS = {
    "+": zoomIn,
    "=": zoomIn,
    "-": zoomOut,
    "_": zoomOut,
    "0": function (view) { view.fit(); },
    ArrowLeft: function (view) { panBy(view, PAN_STEP, 0); },
    ArrowRight: function (view) { panBy(view, -PAN_STEP, 0); },
    ArrowUp: function (view) { panBy(view, 0, PAN_STEP); },
    ArrowDown: function (view) { panBy(view, 0, -PAN_STEP); },
  };

  // Makes the drawn graph a tab stop that takes the keys; a graph drawn again replaces the
  // view it had.
  function attach(view) {
    view.svg
      .attr("tabindex", "0")
      .attr("aria-label", view.label + ". Arrow keys pan it, plus and minus zoom, 0 fits it to the pane.");
    view.svg.on("keydown.navigation", function () {
      var event = d3.event;
      // the browser's own zoom and shortcuts stay as they are
      if (event.ctrlKey || event.metaKey || event.altKey || !KEYS.hasOwnProperty(event.key)) {
        return;
      }
      event.preventDefault();
      KEYS[event.key](view);
    });
    return view;
  }

  // Undoes attach() for a graph that is no longer drawn: it is not a tab stop, and the page
  // gets its keys back.
  function detach(svg) {
    svg.on("keydown.navigation", null).attr("tabindex", null).attr("aria-label", null);
  }

  return {attach: attach, detach: detach, zoomIn: zoomIn, zoomOut: zoomOut, panBy: panBy};
})();
