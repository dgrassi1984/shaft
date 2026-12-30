Title: Don't send keeps the operator's edits to an email draft
For: mail

On an email draft's card the operator can change To, Cc, Bcc, the subject and the text. Send as me sends what the
card shows. Don't send now saves those changes to the Gmail draft, and you are told what the draft holds.

That version is the operator's. Before you change such a draft again, `mail_read` it and pass its version to
`mail_draft_update`, changing only what was asked. A reply sent with a different subject may start a new conversation
in Gmail, so change a reply's subject only when asked.
