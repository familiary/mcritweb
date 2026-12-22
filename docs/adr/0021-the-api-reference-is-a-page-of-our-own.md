# The API reference is a page of our own, not Swagger UI

---
status: accepted — 2026-12-16, with #448
---

mcrit describes its REST API in an OpenAPI document at `GET /openapi.json`
(familiary/mcrit#335, added by #388). MCRITweb's `/api` forwards most of that API, under the roles of
its own accounts, and answers some operations itself. #448 asks for a reference of it:
`/api/openapi.json`, adapted from the backend's document, and a page, `/api/docs`, where
each operation can be read and tried.

The usual way to show an OpenAPI document is Swagger UI or Redoc. Both are a single-page
application of several hundred kilobytes of JavaScript, usually loaded from a CDN.

## The decision

`/api/docs` is an ordinary Jinja page, rendered on the server from the adapted document,
with one small script of our own (`static/api_docs.js`) for the filter and the "Try it"
forms.

- **Offline labs.** MCRITweb runs in labs with no way out to the internet. A page that
  needs a CDN does not work there at all.
- **The Content-Security-Policy.** Scripts run only with the page's nonce
  (`SCRIPT_POLICY`), and `connect-src` is `'self'`. Vendoring Swagger UI would keep it
  offline, but it builds its markup and styles at run time, and its "Try it out" can send
  a request to any server the document names. It would need the policy loosened for
  this one page.
- **The token.** The page's forms send the user's API token, which Settings fetches on a
  click and never prints (#346). Our script does the same: it holds the token in memory,
  sends it only to this origin's `/api`, and builds each URL from the operation's path
  with every parameter encoded into its place. Swagger UI keeps an authorization in
  `localStorage` when asked to persist it, and its request URLs come from the document.
- **One look.** The page uses the navbar, the theme (light and dark) and the Bootstrap
  subset the other pages use, and the accessibility, theme and CSP tests walk it like any
  other page.
- **Readable without JavaScript.** Every operation, its parameters, responses and the
  curl and `McritClient` examples are in the HTML, each under a stable anchor
  (`/api/docs#requestMatchesForSample`).

## Consequences

- What OpenAPI can say and the page does not show (schemas in depth, callbacks, links)
  is in `/api/openapi.json` for any tool that reads it. The page shows what a user of the
  token API needs: method, path, parameters, body type, responses, role, job or not.
- A backend without the document (mcrit before familiary/mcrit#388) still gets a
  reference, built from `api.ROUTES`: every operation and role, with forwarded
  operations' parameters, bodies and responses incomplete. The page and the document say
  so. Refusing would have left the workflow, account and administration operations,
  which the backend has no part in, undocumented too.
- The reference is rendered once per document, role and address and kept in memory; the
  document itself is kept for five minutes and then revalidated with the backend's ETag.
