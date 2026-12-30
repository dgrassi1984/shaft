Title: Footnotes in documents

A document in `notes/docs/` can now have footnotes. The operator adds them with a button in the editor, and you can
write them too: `[^1]` in the text, and `[^1]: The note.` on a line of its own at the end of the file. A longer note
goes on in lines indented by four spaces.

The label only ties the two together. The page numbers the notes by their order in the text, so give a new note a label
that is not used yet and leave the other labels as they are. When you move or rewrite a passage, keep its `[^1]`. When
you delete one, delete its note only if no other `[^1]` in the text still uses it. In Word they become real footnotes.

A bracketed number such as `[3]` is not a footnote. It is the operator's own reference: leave it as it is.
