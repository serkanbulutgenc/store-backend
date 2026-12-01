# Static pages are one model, living at the top level of the Storefront

Legal pages become **Static pages**: Owner and Staff can create new ones under the Approval rule, and each opens at `/<slug>` instead of `/yasal/<slug>`. The seven original pages stay as **Required pages**: always published, edited only by the Owner, never deleted, and the only pages a Consent record points at. All code, API, permission and table names move from `legal_*` to Static page names. This extends [ADR 0002](0002-legal-pages-are-immutable-versions-in-the-database.md): versions stay immutable, but one is now made only when text goes live, since drafts and pending changes are editable. It also replaces 0002's search for Shoppers, which is removed together with the `/yasal` index and the rule that the Footer menu links to it.

We rejected two separate models (a fixed Legal page beside a free Static page): it would duplicate the editor, versioning, URLs and Menu targets for pages that differ only in who may change them. We rejected keeping a prefix such as `/yasal` or `/sayfa`: the Owner wants addresses like `/hakkimizda`.

## Consequences

- Page URLs and application routes share one namespace. A page may not take an address the Storefront uses, and **every new top-level route must first be checked against existing page URLs, past ones included**, and added to the reserved list. Otherwise the route silently hides a page.
- Old `/yasal/<slug>` addresses must keep redirecting, because they appear in sent emails and menus. `yasal` stays reserved.
- Deleting a page removes its versions. This is safe only because Required pages, the ones Consent records point at, cannot be deleted.
