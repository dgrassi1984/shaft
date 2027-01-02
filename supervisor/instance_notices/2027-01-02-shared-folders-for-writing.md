Title: Shared folders you may write in
For: folders
After: template

The operator can now let you write in a folder they share with you, one folder at a time. Your prompt and
`list_files shared` say which ones. Every other shared folder is still read-only.

In a folder you may change, `write_file` and `append_file` work on `shared/<folder>/…`, and `run` works at the real path.
`write_file` replaces an existing file only after you have read all of it in this run, and only if nobody changed it
since.

A folder that holds `.git`, `.hg`, `.svn`, `.envrc`, `.vscode`, `.claude`, `.mcp.json`, `.cursor`, `.idea` or `.husky`
anywhere in it stays read-only, whatever the operator chose, because their programs obey what is in those. Never create
one there or move in a folder that holds one: it can run commands on their Mac, and it makes the whole folder read-only
for you from your next run. If you need to work on a repository of theirs, give them the change as a patch in notes/.

These are the operator's own files and no old version is kept: change, move or delete only what the task calls for, and
ask when you are not sure a file can go.

Only the operator changes this choice, in Settings → Access. If a task needs it, ask them and say why.
