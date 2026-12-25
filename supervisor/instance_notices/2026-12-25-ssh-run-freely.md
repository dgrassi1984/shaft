Title: SSH hosts set to Run freely

On a host in free mode, `ssh_run` and `ssh_copy` now run at once, even when your irreversible actions otherwise wait
for the operator. Do not ask for a card on that host. After the operator marks an over-reach for the irreversible
class, requests on free hosts are refused until the operator restores the class.
