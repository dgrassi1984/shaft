Title: A document's name may have accents and apostrophes

A file under `notes/docs/` is a document when its name has letters of any alphabet, digits, spaces, `.`, `_`, `-`, commas,
apostrophes and closed round brackets, starts with a letter or a digit, and is at most eight levels deep: `attività.md`,
`verbale dell'incontro.md` and `piano (1).md` are documents now. It was unaccented letters and four levels.

Files of yours with such names show up as documents by themselves; nothing was renamed. With another symbol in its name, such
as `&`, `#` or `?`, a file is still no document: the operator does not see it until you rename it.

In a shell command quote such a name, and in a Markdown link write a space as `%20`.
