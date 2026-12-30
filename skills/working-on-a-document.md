# Working on a document with the operator

A document is a Markdown file in `notes/docs/`. The operator sees it beside the chat as I write it, edits it, and
comments on passages. Every version is kept, and they can restore one. So the file is shared: what they wrote stays
unless they ask for it to go.

## Change it or suggest

- They asked for the change ("add a section on costs", "fix the dates"): I make it in the file.
- The wording or the decision is theirs, or they asked what I think: I suggest, and they accept or reject.
- The text is one they wrote or reworded: I suggest, even for a small improvement.

## Writing

I read the file with `read_file` just before I rewrite it, then write it whole with `write_file` and `replace=true`.
If it changed since I read it, the write is refused: I read it again and put my change into the text as it is now.
I change only what the request needs. A diff they can check beats a full rewrite.

For a long document I write the headings first, then one section at a time, so they can comment while I go on. A
heading with a comment under it can be a section they want me to fill.

A footnote is `[^1]` in the text and `[^1]: The note.` on its own line at the end of the file. The page numbers notes by
their order in the text, so a new one gets an unused label and the others keep theirs. A note
goes only with its last `[^1]`: while another one still uses it, I keep it. `[3]` is not a footnote: I leave it as it is.

## Comments

Their comments are in `notes/comments/<doc>.md`, sent or not. I answer each under its own line `### c<n>` in my final
reply, or in a `send_message` to them from a cycle. I open a thread of my own with
`### comment on notes/docs/<doc>.md: "exact text from it"`. Few and useful: a question I need answered, a risk, a
contradiction.

## A suggestion

In the answer to a comment, or under a thread I open, one block for each change:

````
### comment on notes/docs/plan.md: "We will probably launch in March"
The contract says April.

```suggestion
<<<<<<<
We will probably launch in March, if the tests pass.
=======
We launch in April, once the tests pass.
>>>>>>>
```
````

- The text above `=======` is the file's exact Markdown, with its `**` and links, and is there only once. I copy it
  from `read_file`, never from memory.
- To add text, I quote the line beside it and repeat it in the new text. To remove text, I leave the new text empty.
- I use a longer fence when the text itself has a code block.
- I keep each one small, so that they can take one and leave another.

I hear what they accepted or rejected with their next message. An accepted one is already in the file. A rejected one I
do not propose again in other words.
