// The function comparison page (data.match_functions), issue #74.
//
// main_duo.js renders the two control flow graphs and colours their blocks by
// how well they matched; this adds what happens *between* the graphs:
//
//   * synchronised panning and zooming, relative to each graph's own fit-to-view
//   * linked highlighting - hovering a block outlines the blocks it matched on
//     the other side, clicking it centres the other graph on its first partner
//   * a "combined" view in the manner of BinDiff: both functions merged into one
//     graph, served by explore.fetchCombinedDotGraph and rendered here
//
// main_duo.js calls onGraphShown(graph_id) once a graph is on screen and records
// its zoom behaviour in graph_zooms; nothing else of it is touched. Everything
// here needs d3 v3, graphlib-dot and dagre-d3 from trace_CFG/lib, loaded by the
// template before this file.

var FunctionCompare = (function () {
  var config = {nodeMatches: {a: {}, b: {}}, combinedUrl: null};
  var isSyncEnabled = true;
  var isMirroring = false;      // re-entrancy guard while one graph updates the other
  var combined = null;          // {graph, zoom, svg, inner} once the combined view rendered
  var isCombinedLoading = false;
  var isCombinedWanted = false; // Combined was pressed before both graphs were drawn
  var whenCombinedShown = null; // the next step of the combined graph, waiting for its pane

  var OTHER = {a: "b", b: "a"};

  function init(options) {
    config.nodeMatches = options.nodeMatches || config.nodeMatches;
    config.combinedUrl = options.combinedUrl || null;

    var syncToggle = document.getElementById("syncGraphs");
    if (syncToggle) {
      isSyncEnabled = syncToggle.checked;
      syncToggle.addEventListener("change", function () {
        isSyncEnabled = this.checked;
      });
    }
    d3.selectAll("input[name=viewMode]").on("change", function () {
      setViewMode(this.value);
    });
    // Combined is offered once both graphs are drawn (onGraphShown), and the page draws
    // them only when they come into view or a control above them is used. Pressing it
    // before then starts the drawing, and is remembered until the option is there. A
    // disabled radio gets no click in Chromium, only the pointerdown, so that is what
    // its label listens for; pressing Side by side meanwhile takes the wish back.
    d3.selectAll("input[name=viewMode]").each(function () {
      var radio = this;
      if (radio.parentNode.tagName !== "LABEL") {
        return;
      }
      radio.parentNode.addEventListener("pointerdown", function () {
        var combinedToggle = document.getElementById("viewCombined");
        if (combinedToggle && combinedToggle.disabled) {
          isCombinedWanted = radio === combinedToggle;
        }
      });
    });

    var resetButton = document.getElementById("resetView");
    if (resetButton) {
      resetButton.addEventListener("click", resetView);
    }
    if (typeof GraphNavigation !== "undefined") {
      d3.select("#zoomIn").on("click", function () {
        shownViews().forEach(function (view) { GraphNavigation.zoomIn(view); });
      });
      d3.select("#zoomOut").on("click", function () {
        shownViews().forEach(function (view) { GraphNavigation.zoomOut(view); });
      });
    }
  }

  // --- zoom buttons and keys, #383 -------------------------------------------------

  // The keys on a focused graph drive its zoom, as the mouse does, so the sync follows;
  // 0 is Reset view. Null without graph_navigation.js, which leaves the mouse.
  function attachNavigation(target, label) {
    if (typeof GraphNavigation === "undefined") {
      return null;
    }
    return GraphNavigation.attach({svg: target.svg, zoom: target.zoom, fit: resetView, label: label});
  }

  // What the zoom buttons act on: the combined graph when it is shown, otherwise graph A,
  // which the sync carries over to B, and B as well when the sync is off.
  function shownViews() {
    var combinedToggle = document.getElementById("viewCombined");
    if (combinedToggle && combinedToggle.checked) {
      return combined !== null && combined.view ? [combined.view] : [];
    }
    var views = [];
    ["a", "b"].forEach(function (graph_id) {
      var entry = graph_zooms[graph_id];
      if (entry && entry.view && (views.length === 0 || !isSyncEnabled)) {
        views.push(entry.view);
      }
    });
    return views;
  }

  // Put every graph back to the fit-to-pane it was rendered with. Needed because the
  // two graphs are fitted independently - a 40-block function and a 90-block one get
  // different initial scales - and the sync mirrors the *ratio* of a zoom, so that
  // difference is preserved by design however much you zoom. Without a way back, a
  // few wheel turns leave the two sides at scales that cannot be reconciled by hand.
  function resetView() {
    ["a", "b"].forEach(function (graph_id) {
      var entry = graph_zooms[graph_id];
      if (!entry) {
        return;
      }
      var translate = [0, 0];
      entry.zoom.scale(entry.initialScale).translate(translate);
      entry.lastScale = entry.initialScale;
      entry.lastTranslate = translate.slice();
      applyTransform(entry, translate, entry.initialScale);
    });
    if (combined !== null && combined.initialScale !== undefined) {
      combined.zoom.scale(combined.initialScale).translate([0, 0]);
      combined.inner.attr("transform", "translate(0,0)scale(" + combined.initialScale + ")");
    }
  }

  // --- synchronised pan and zoom ------------------------------------------------

  function applyTransform(entry, translate, scale) {
    entry.inner.attr("transform", "translate(" + translate + ")scale(" + scale + ")");
  }

  // Called by main_duo.js once graph `graph_id` is rendered and fitted to its pane.
  function onGraphShown(graph_id) {
    var entry = graph_zooms[graph_id];
    if (!entry) {
      return;
    }
    entry.lastScale = entry.zoom.scale();
    entry.lastTranslate = entry.zoom.translate().slice();
    // The combined view hides the side-by-side panes; a graph fitted while hidden
    // measures a zero-sized pane and ends up with a negative scale. So the switch
    // is offered only once both graphs are on screen.
    if (graph_zooms.a && graph_zooms.b) {
      // the zoom buttons too: pressed before there is a graph, they would do nothing (#383)
      d3.selectAll("#zoomIn, #zoomOut").property("disabled", false);
      var combinedToggle = document.getElementById("viewCombined");
      if (combinedToggle) {
        combinedToggle.disabled = false;
        if (isCombinedWanted) {
          isCombinedWanted = false;
          // once main_duo.js has finished drawing the graph that called this
          setTimeout(function () {
            combinedToggle.click();
          }, 0);
        }
      }
    }
    // Replace the zoom listener main_duo.js installed with one that also drives
    // the other graph. What is mirrored is the *change*: the scale factor and the
    // pan in screen pixels. Both graphs are fitted to their panes independently and
    // a click may have centred one of them elsewhere, so absolute values would snap
    // the other graph back on the next wheel turn.
    entry.zoom.on("zoom", function () {
      var scale = d3.event.scale;
      var translate = d3.event.translate.slice();
      applyTransform(entry, translate, scale);
      var scaleFactor = scale / entry.lastScale;
      var delta = [translate[0] - entry.lastTranslate[0], translate[1] - entry.lastTranslate[1]];
      entry.lastScale = scale;
      entry.lastTranslate = translate;
      if (!isSyncEnabled || isMirroring) {
        return;
      }
      var other = graph_zooms[OTHER[graph_id]];
      if (!other || other.lastScale === undefined) {
        return;
      }
      isMirroring = true;
      var otherScale = other.lastScale * scaleFactor;
      var otherTranslate;
      if (Math.abs(scaleFactor - 1) < 1e-9) {
        // a pan: the same pixel offset on both sides
        otherTranslate = [other.lastTranslate[0] + delta[0], other.lastTranslate[1] + delta[1]];
      } else {
        // a zoom keeps one screen point fixed; recover it from this graph's before
        // and after (t' = p - (p - t) * k) and zoom the other graph around the same
        // point from *its own* translate, so graphs that were offset against each
        // other (after a click-to-centre, say) stay offset rather than drifting
        var lastTranslate = [translate[0] - delta[0], translate[1] - delta[1]];
        var fixedPoint = [
          (translate[0] - scaleFactor * lastTranslate[0]) / (1 - scaleFactor),
          (translate[1] - scaleFactor * lastTranslate[1]) / (1 - scaleFactor),
        ];
        otherTranslate = [
          fixedPoint[0] - (fixedPoint[0] - other.lastTranslate[0]) * scaleFactor,
          fixedPoint[1] - (fixedPoint[1] - other.lastTranslate[1]) * scaleFactor,
        ];
      }
      other.zoom.scale(otherScale).translate(otherTranslate);
      other.lastScale = otherScale;
      other.lastTranslate = otherTranslate;
      applyTransform(other, otherTranslate, otherScale);
      isMirroring = false;
    });
    entry.view = attachNavigation(entry, "Control flow graph of function " + graph_id.toUpperCase());
    installLinkedHighlighting(graph_id);
  }

  // --- linked highlighting --------------------------------------------------------

  function nodesOf(graph_id) {
    return d3.selectAll("#graphContainer_" + graph_id + " g.node.enter");
  }

  function partnersOf(graph_id, nodeId) {
    var matches = config.nodeMatches[graph_id] || {};
    return matches[nodeId] || [];
  }

  function installLinkedHighlighting(graph_id) {
    // namespaced listeners, so the ones main_duo.js installed keep running
    nodesOf(graph_id)
      .on("mouseover.link", function (nodeId) {
        var partners = partnersOf(graph_id, nodeId);
        nodesOf(OTHER[graph_id]).classed("matched", function (otherId) {
          return partners.indexOf(otherId) !== -1;
        });
        d3.select(this).classed("matched", partners.length > 0);
      })
      .on("mouseout.link", function () {
        nodesOf("a").classed("matched", false);
        nodesOf("b").classed("matched", false);
      })
      .on("click.link", function (nodeId) {
        var partners = partnersOf(graph_id, nodeId);
        if (partners.length > 0) {
          centerOn(OTHER[graph_id], partners[0]);
        }
      });
  }

  // Pan graph `graph_id` so that node `nodeId` sits in the middle of its pane, at
  // the current scale. Deliberately not mirrored to the other graph.
  function centerOn(graph_id, nodeId) {
    var entry = graph_zooms[graph_id];
    if (!entry) {
      return;
    }
    var node = nodesOf(graph_id).filter(function (d) { return d === nodeId; });
    if (node.empty()) {
      return;
    }
    var position = d3.transform(node.attr("transform")).translate;
    var scale = entry.zoom.scale();
    var bounds = entry.svg.node().getBoundingClientRect();
    var translate = [bounds.width / 2 - position[0] * scale, bounds.height / 2 - position[1] * scale];
    entry.zoom.translate(translate);
    entry.lastTranslate = translate.slice();
    applyTransform(entry, translate, scale);
  }

  // --- combined view ----------------------------------------------------------------

  function setViewMode(mode) {
    var sideBySide = document.getElementById("xcfg_container");
    var combinedPane = document.getElementById("xcfg_combined");
    if (!sideBySide || !combinedPane) {
      return;
    }
    if (mode === "combined") {
      sideBySide.style.display = "none";
      combinedPane.style.display = "block";
      if (whenCombinedShown !== null) {
        var step = whenCombinedShown;
        whenCombinedShown = null;
        step();
      }
      if (combined === null) {
        loadCombined();
      }
    } else {
      combinedPane.style.display = "none";
      sideBySide.style.display = "block";
    }
  }

  function loadCombined() {
    if (isCombinedLoading || !config.combinedUrl) {
      return;
    }
    isCombinedLoading = true;
    // a failed load's message goes when the next load starts: its note stands in the same place
    d3.select("#combined_error").classed("hidden", true).text("The combined graph could not be loaded.");
    d3.select("#loading_c").classed("hidden", false);
    d3.xhr(config.combinedUrl).header("Content-Type", "text/plain").get(function (error, result) {
      if (error || !result.responseText) {
        isCombinedLoading = false;
        d3.select("#loading_c").classed("hidden", true);
        d3.select("#combined_error").classed("hidden", false);
        return;
      }
      // the same line-ending fixup main_duo.js applies before parsing
      var dotFile = result.responseText.replace(/\\l/g, "\n");
      var graph;
      try {
        graph = graphlibDot.parse(dotFile);
      } catch (error) {
        // not a dot graph, such as the login page of a lapsed session: said as for a failed
        // fetch, and the next press of Combined fetches the graph again
        isCombinedLoading = false;
        d3.select("#loading_c").classed("hidden", true);
        d3.select("#combined_error").classed("hidden", false);
        throw error;
      }
      // laid out in a worker, as the two single graphs are (main_duo.js); the loading note
      // stays up until it is drawn
      onceCombinedShown(function () {
        layOutGraph(graph, "#graphContainer_c", function (laidOut) {
          onceCombinedShown(function () {
            isCombinedLoading = false;
            d3.select("#loading_c").classed("hidden", true);
            renderCombined(graph, laidOut);
          });
        }, function () {
          // dagre failed on it, as it overflows its stack on a large combined graph; the next
          // press tries again
          isCombinedLoading = false;
          d3.select("#loading_c").classed("hidden", true);
          d3.select("#combined_error").classed("hidden", false)
            .text("The combined graph of " + graph.nodes().length + " blocks could not be laid out.");
        });
      });
    });
  }

  // The blocks are measured, and the graph fitted to its pane, from what the pane shows: a
  // hidden pane measures nothing, and the graph was drawn at scale(-Infinity). So the graph is
  // measured and drawn only while the combined view is shown; what comes back while the
  // side-by-side view is, waits until the combined view is shown again.
  function onceCombinedShown(step) {
    var combinedPane = document.getElementById("xcfg_combined");
    if (combinedPane && combinedPane.getClientRects().length > 0) {
      step();
    } else {
      whenCombinedShown = step;
    }
  }

  function renderCombined(graph, laidOut) {
    var svg = d3.select("#graphContainer_c");
    var inner = d3.select("#graphContainer_c g");
    var renderer = new dagreD3.Renderer();
    if (laidOut) {
      renderer.layout({ run: function () { return laidOut; } });
    }
    renderer.run(graph, inner);

    // colours and dashes come as attributes on the dot graph, see
    // functiondiff.build_combined_dot_graph. The colours are var(--cfg-...)
    // references (#70): they go to .style() as they are and the stylesheet in
    // force, light or dark, resolves them
    d3.selectAll("#graphContainer_c g.node.enter").each(function (nodeId) {
      var attributes = graph.node(nodeId);
      var node = d3.select(this);
      if (attributes.fillcolor) {
        node.select("rect").style("fill", attributes.fillcolor);
      }
      node.classed("only-in-" + attributes.side, attributes.side === "a" || attributes.side === "b");
    });
    d3.selectAll("#graphContainer_c g.edgePath.enter").each(function (edgeId) {
      if (!graph.hasEdge(edgeId)) {
        d3.select(this).remove();
        return;
      }
      var attributes = graph.edge(edgeId);
      var edge = d3.select(this);
      if (attributes.color) {
        edge.select("path").style("stroke", attributes.color);
      }
      edge.classed("dashed", attributes.style === "dashed");
    });
    d3.selectAll("#graphContainer_c g.edgeLabel.enter").each(function (edgeId) {
      if (!graph.hasEdge(edgeId)) {
        d3.select(this).remove();
      }
    });

    // fit to the pane, as main_duo.js does for the two single graphs
    var bbox = svg.node().getBBox();
    var bounds = svg.node().getBoundingClientRect();
    var initialScale = Math.min((bounds.width - 16) / bbox.width, (bounds.height - 16) / bbox.height);
    // bounded around the fitted scale, as main_duo.js bounds the two single graphs (#383)
    var zoom = d3.behavior.zoom().on("zoom", function () {
      inner.attr("transform", "translate(" + d3.event.translate + ")scale(" + d3.event.scale + ")");
    }).scaleExtent([Math.min(initialScale, 1) / 20, Math.max(initialScale, 1) * 20]);
    svg.call(zoom).on("dblclick.zoom", null);
    zoom.scale(initialScale).event(svg);
    combined = {graph: graph, zoom: zoom, svg: svg, inner: inner, initialScale: initialScale};
    combined.view = attachNavigation(combined, "Combined control flow graph");

    installCombinedTooltip(graph);
  }

  // A matched block shows A's instructions; where B's differ they travel in the
  // node's `comment` and are shown while hovering the block.
  function installCombinedTooltip(graph) {
    var tooltip = d3.select("#tooltip_c");
    d3.selectAll("#graphContainer_c g.node.enter")
      .on("mouseover.tooltip", function (nodeId) {
        var attributes = graph.node(nodeId);
        if (!attributes.comment) {
          return;
        }
        var frame = d3.select("#xcfg_combined").node();
        var position = d3.mouse(frame);
        tooltip
          .classed("hidden", false)
          .select("#value_c")
          .text("B:\n" + attributes.comment);
        placeCfgTooltip(tooltip.node(), frame, position);
      })
      .on("mouseout.tooltip", function () {
        tooltip.classed("hidden", true);
      });
  }

  return {
    init: init,
    onGraphShown: onGraphShown,
    centerOn: centerOn,
    setViewMode: setViewMode,
    resetView: resetView,
  };
})();

// the hook main_duo.js calls after rendering a graph
function onGraphShown(graph_id) {
  FunctionCompare.onGraphShown(graph_id);
}

// Puts a block's hover tooltip next to the pointer and keeps all of it in view: inside
// the pane it belongs to (#xcfg_left, #xcfg_right or #xcfg_combined, each a positioned
// box that clips what overflows it) and above the bottom of the window. The box is as
// wide as its longest line, up to the pane's width; only text wider than the pane
// wraps, inside the box. `mouse` is the pointer's position relative to `frame`. Called
// with the tooltip already shown, since a hidden box has no size to measure.
function placeCfgTooltip(tooltip, frame, mouse) {
  var gap = 12;
  // the whitespace rules go on the text, not the box: the template indents the <p>
  // inside it, and preserved, that indentation is a blank line above and below
  var text = tooltip.querySelector("p") || tooltip;
  text.style.whiteSpace = "pre";
  text.style.overflowWrap = "normal";
  tooltip.style.whiteSpace = "normal";
  // the width set below is the whole box's, padding included, whatever the stylesheet says
  tooltip.style.boxSizing = "border-box";
  tooltip.style.maxWidth = "none";
  tooltip.style.left = "0px";
  tooltip.style.top = "0px";
  tooltip.style.width = "max-content";
  // the pane's inner width, less a pixel either side so a box exactly as wide as the
  // pane does not touch its clipping edge
  var room = Math.max(0, frame.clientWidth - 2);
  // fractional, and rounded up: offsetWidth rounds down, and a box a fraction of a
  // pixel narrower than its longest line wraps it
  var natural = Math.ceil(tooltip.getBoundingClientRect().width);
  var width = Math.min(natural, room);
  if (natural > room) {
    text.style.whiteSpace = "pre-wrap";
    text.style.overflowWrap = "anywhere";
  }
  tooltip.style.width = width + "px";
  var height = tooltip.offsetHeight;
  var left = Math.max(0, Math.min(mouse[0] + gap, frame.clientWidth - width));
  // below the pointer, or above it when below would leave the pane or the window;
  // clientHeight, not innerHeight, which counts a horizontal scrollbar as visible
  var frameTop = frame.getBoundingClientRect().top;
  var bottom = Math.min(frame.clientHeight, document.documentElement.clientHeight - frameTop);
  var top = mouse[1] + gap;
  if (top + height > bottom) {
    top = mouse[1] - gap - height;
  }
  // a box that fits neither above nor below ends at the bottom edge. One taller than the
  // whole visible part of the pane starts at its top and is cut off by the pane, which
  // clips; a block that long is rare, and the pointer is over it, not under the tooltip.
  top = Math.max(0, -frameTop, Math.min(top, bottom - height));
  tooltip.style.left = left + "px";
  tooltip.style.top = top + "px";
}
