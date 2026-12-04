# Bulk actions apply per item, with their own endpoint and one audit entry each

Each Dashboard batch action has its own admin endpoint that takes the selected items (at most 100, one page) and returns one result per item: success, or an error code and message. Items succeed or fail independently. Because requests are atomic (`ATOMIC_REQUESTS`), each item runs in its own savepoint.

An item goes through the same service function as the single action, so permissions, state rules, input guards and emails are identical. Bulk mark paid therefore still sends an amount per Order (see 0001). Where the single action has a state rule (Orders, Returns), an item in the wrong state fails with that rule's error. Where it would accept a repeat (Reviews, Products, Contact threads), an item already in the target state is skipped, reported as such, and not audit-logged. Each changed item gets its own audit entry, with nothing linking the entries of one batch.

We rejected looping over single-item endpoints in the browser (many requests, no per-item reason), all-or-nothing batches (one stale row blocks the rest) and a batch id on the Audit log (a schema change nobody needs yet). Bulk delete, refund and cancel are deliberately not offered.
