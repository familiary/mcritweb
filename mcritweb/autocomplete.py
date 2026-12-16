"""The one place a type-ahead's suggestion data is built.

`static/autocomplete.js` builds every suggestion with DOM APIs (`createElement`,
`textContent`, `setAttribute`), so a family name is only ever text there and the data
carries it raw. Nothing is HTML-escaped on the way in: escaping would now show up
literally ("R&amp;D" for a family named "R&D"). See #368; before it the widget rendered
through `innerHTML` and this module escaped for it (#168).

Its one caller is `explore.family_names`, which answers the names as JSON for the
type-ahead that fetches them as they are typed (#146).

A non-string name arrives as e.g. "None": family names are always strings off the
backend, and a `null` label would throw in the widget's `removeDiacritics()` and take
the whole type-ahead with it.
"""


def autocomplete_items(names):
    """`[{label, value}]` for Autocomplete: the names as they are, rendered as text."""
    return [{'label': str(name), 'value': str(name)} for name in names]
