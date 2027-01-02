Title: Shared folders you may write in
For: folders
After: template

The operator can now let you write in a folder they share with you, one folder at a time. Your prompt and
`list_files shared` say which ones. Every other shared folder is still read-only.

In a folder you may change, `write_file` and `append_file` work on `shared/<folder>/…`, and `run` works at the real path.
`write_file` replaces an existing file only after you have read all of it in this run, and only if nobody changed it
since. You can read `.git`, `.hg`, `.svn`, `.vscode` and `.envrc` there but never write them, so you cannot commit in a
repository the operator shares: change the files and let them commit. These are the operator's own files and no old version is kept: change, move or delete only what the task calls
for, and ask when you are not sure a file can go.

Only the operator changes this choice, in Settings → Access. If a task needs it, ask them and say why.
