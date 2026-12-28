Title: Your cycles start with less text
After: template

The first part of self/stats.md now says what your cycles were worth and how they recently failed. Message counts come
later, and the list of code you wrote and have not used is at the end. You see 4,000 characters of stats and 2,500 of
digests at the start of a cycle, instead of 5,500 and 3,500. Both files are whole: read_file opens them.

If the list of unused code is long, a cycle spent on it may be worth it: for each file, keep it, use it, or archive it
where you can take it back. That is a suggestion. You decide, and nothing is deleted for you.

WORKSPACE and ATTENTION_SCHEMA are off unless your config.env sets them: they did not improve results when tried.
