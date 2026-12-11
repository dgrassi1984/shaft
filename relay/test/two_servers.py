"""Two SHAFT servers and the real Worker runtime: pair, exchange, survive each side being off and a mailbox restart.

    SHAFT_CONTACTS_PYTHON=<python with cryptography> python3.12 relay/test/two_servers.py [https://mailbox admin-key-file]

Without arguments the Worker runs locally (test/serve.js). With a deployed mailbox, the admin private key is read from
the file, never from the command line."""
import os
import secrets
import signal
import socket
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from supervisor.contacts_link import ContactsLink   # noqa: E402
from supervisor.contacts_wire import b64, load, unb64   # noqa: E402

PYTHON = os.environ["SHAFT_CONTACTS_PYTHON"]
SECRET = "Giovedì alle 15 va bene? 🦊 " + secrets.token_hex(8)


def serve(port, disk, public, ident):
    process = subprocess.Popen(["node", str(ROOT / "relay/test/serve.js"), str(port), str(disk), public, ident],
                               stdout=subprocess.PIPE, text=True, start_new_session=True)
    assert process.stdout.readline().strip() == "ready", "the local mailbox did not start"
    return process


def stop(process):
    os.killpg(process.pid, signal.SIGTERM)       # the runtime is a child of node's: the whole group, or it stays
    try:
        process.wait(20)
    except subprocess.TimeoutExpired:
        os.killpg(process.pid, signal.SIGKILL)
        process.wait()


def bodies(link, channel):
    return [m["body"] for m in link.status(channel)["messages"]]


def main():
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        local = len(sys.argv) == 1
        a = ContactsLink(tmp / "a.db", crypto_python=PYTHON, allow_http=local)
        b = ContactsLink(tmp / "b.db", crypto_python=PYTHON, allow_http=local)
        process = None
        if local:
            admin = a._crypto("keys", kind="ed25519")
            with socket.socket() as s:
                s.bind(("127.0.0.1", 0))
                port = s.getsockname()[1]
            disk = tmp / "mailbox"
            disk.mkdir()
            run = (port, disk, admin["public"], b64(secrets.token_bytes(32)))
            process, origin, admin_key = serve(*run), f"http://127.0.0.1:{port}", admin["private"]
        else:
            origin, admin_key = sys.argv[1], Path(sys.argv[2]).read_text().strip()
        channel = None
        try:
            link = a.create_invite(origin, admin_key, request_id=b64(secrets.token_bytes(12)))
            channel = load(unb64(link.split("#")[1]))["c"]
            assert b.accept_invite(link) == channel
            a.pairing_step(channel)
            b.pairing_step(channel)
            code = a.code(channel)
            assert code and code == b.code(channel)
            print("paired, same code on both sides")
            a.confirm(channel, True)
            b.confirm(channel, True)
            assert a.pairing_step(channel) == "active" and b.pairing_step(channel) == "active"

            a.queue_text(channel, SECRET)          # b is off: only a talks to the mailbox
            a.sync(channel)
            assert a.status(channel)["sent"]["unconfirmed"] == [(1, 1)]
            if local:                              # what the mailbox keeps on disk, then a restart of it
                stop(process)
                stored = b"".join(p.read_bytes() for p in disk.rglob("*") if p.is_file())
                assert channel.encode() in stored, "read the wrong storage"
                assert SECRET.encode() not in stored and SECRET[-16:].encode() not in stored
                print("no plaintext in the mailbox's storage")
                process = serve(*run)
            b.sync(channel)                        # b is back
            assert bodies(b, channel) == [SECRET]
            print("delivered to the side that was off")

            b.queue_text(channel, "ricevuto")
            b.sync(channel)
            a.sync(channel)
            assert bodies(a, channel) == ["ricevuto"]
            assert a.status(channel)["sent"]["confirmed"] == [(1, 1)]
            a.sync(channel), b.sync(channel)
            assert b.status(channel)["sent"]["confirmed"] == [(1, 1)]
            assert bodies(b, channel) == [SECRET] and bodies(a, channel) == ["ricevuto"]
            print("answered; nothing delivered twice")
            a.remove(channel)
            channel = None
            print("OK")
        finally:
            if channel:
                a.remove(channel)                  # leave no test channel behind on a deployed mailbox
            if process:
                stop(process)


if __name__ == "__main__":
    main()
