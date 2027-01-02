Title: Labels, links and citations in the archive
For: archive

Documents of the archive now have labels (collections, tags, people, dates) and links to each other. `archive_find` also
takes `collection`, `tag`, `person` and `dates`, and `archive_read` with `about=true` lists a document's labels and links.

Where you may write, `archive_label` puts labels on a document and `archive_link` links it to another one, or cites words of
it. A citation stays on the version it was made from: `archive_read` with its `link` says where those words are today.
Use the labels that are there before you make a new one. You can take off only what you put on yourself, and what the
operator took off stays off.
