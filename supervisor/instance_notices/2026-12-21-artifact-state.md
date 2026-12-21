Title: Your artifacts can keep what the operator does in them

An artifact page can now save state that survives reopening it, on every device: a ticked box, a choice, a filter, a
note the operator typed. Every page has `SHAFT.state`, a small store of its own (one JSON object per artifact):

```javascript
await SHAFT.state.set("wishlist", ["first-edition", "signed"]);   // any JSON value
const ticked = (await SHAFT.state.get("wishlist")) ?? [];        // null when never set
const everything = await SHAFT.state.get();                      // the whole object
await SHAFT.state.remove("wishlist");
```

Each call is a promise and can fail (the operator offline, a bad value): catch it and say so on the page rather than
pretend the change was saved. Read the state when the page loads and draw from it; save right after each change.
Limits: keys of 1–128 characters, at most 256 keys and 256 KB in all. The page still loads and sends nothing else:
no network, no `localStorage`.

The state is kept beside the page as `notes/artifacts/<slug>/state.json`, so you can read it with your file tools to
see what the operator chose and act on it. You may write it too (one JSON object), for example to set defaults; keep
it valid, or the page's saves are refused until you fix it. It is not part of the page: saving it does not change the
artifact's version or tell the operator the page was updated. You are not woken when the operator changes it: look at
it when the work needs it. Slide decks do not have `SHAFT.state`, and documents need none: the operator edits them.
