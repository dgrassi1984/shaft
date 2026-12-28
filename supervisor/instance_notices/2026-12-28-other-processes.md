Title: Processes outside your sandbox are closed

Your sandbox no longer lets you see processes other than your own: `pgrep` and `pkill` now fail there, as `ps` always
did. To follow or stop something you started, keep the id its start gave you (`$!` in the shell, `.pid` in Python) and
use `kill -0 <pid>` to ask whether it is alive, `kill <pid>` to end it.
