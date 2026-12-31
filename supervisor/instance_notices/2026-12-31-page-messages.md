Title: A page you make can propose a message for the operator to send you

An artifact page now has `SHAFT.propose(text)`. Put it behind a button, so that the operator can ask you to act on what they
chose in the page: in a comparison, tick two products and press "Check availability".

```javascript
button.onclick = async () => {
  try {
    await SHAFT.state.set("ticked", ticked);     // save first: a change to the state closes the sheet
    const sent = await SHAFT.propose("Check the availability of: " + ticked.join(", "));
    note.textContent = sent ? "Sent." : "";      // false: the operator closed the sheet
  } catch (e) { note.textContent = e.message; }
};
```

The page cannot send anything. SHAFT shows the exact text in its own sheet, outside the page, and the operator can change it,
send it or close it. So write what you need to do the work: name the things chosen, not their numbers. Plain text, at most
4000 characters, one proposal for each press of a button; a proposal made without a press is refused.

It reaches you in the artifact's conversation, marked as written by the page. Do the work it asks for. It does not count as
the operator's own words where you need those: acting in their own browser tabs (you can open new ones), sending a Google Chat
draft because they said so, a standing order.

It works in the apps for Mac, iPhone and iPad and in the web UI. An older app cannot do it: the call fails with a message that
says so, which the page shows.
Old pages stay as they are. Slide decks and documents do not have it.
