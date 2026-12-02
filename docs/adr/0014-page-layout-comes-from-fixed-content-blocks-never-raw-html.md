# Page layout comes from fixed Content blocks, never raw HTML

Owner and Staff need more than plain formatting on Static pages and Campaign pages. They get a fixed set of **Content blocks** (tabs, collapsible, callout, button, icon button), written as Markdown directives (`:::collapsible[Title]`) and rendered by the Storefront. Raw HTML is still not rendered. Adding a block type is a code change.

We rejected raw HTML, even sanitised. Staff write drafts that the Owner previews while signed in, so a gap in the sanitiser is a script running as the Owner; free markup can also break the layout and accessibility. This is the same reasoning as [ADR 0012](0012-homepage-is-one-approved-document-of-code-defined-sections.md). We also rejected a visual (WYSIWYG) editor: the stored text stays plain Markdown.

**Required pages have no Content blocks.** Consent records point at their versions, and a tab or a closed collapsible could hide terms the Shopper is accepting. The server refuses to save a Required page that contains one.

## Consequences

- A mistyped or unknown block shows its inner text plainly and the editor warns; apart from the Required page rule, the server does not check block syntax.
- Text in closed collapsibles and inactive tabs stays in the page's HTML.
- Anything that makes a plain-text summary of page text must strip the block syntax.
- Stored versions keep the directive text, so a block's syntax cannot be dropped or changed without still rendering old versions.
- A need such as a map or video embed gets its own block, not an HTML escape hatch.
