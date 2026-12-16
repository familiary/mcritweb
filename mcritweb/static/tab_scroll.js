// A tab list is one row that scrolls sideways on a narrow screen (see .nav-pills[role=tablist]
// in style.css). When a tab is shown - by a click, the keyboard, or the page opening on one -
// bring it into view, so the active tab is never off-screen.
function scrollTabIntoView(tab) {
  if (tab && tab.scrollIntoView) {
    tab.scrollIntoView({inline: 'nearest', block: 'nearest'});
  }
}

document.addEventListener('shown.bs.tab', function (event) {
  scrollTabIntoView(event.target);
});

// a tab the server rendered active (/settings?tab=...) never fires shown.bs.tab
document.addEventListener('DOMContentLoaded', function () {
  document.querySelectorAll('.nav-pills[role=tablist] .nav-link.active').forEach(scrollTabIntoView);
});
