"""Policy and durable execution of actions in the operator's browser."""
from __future__ import annotations

import json
import re
import time
import unicodedata
from datetime import datetime
from urllib.parse import parse_qsl, unquote, urljoin, urlsplit

from . import accounts, action_ticket, core, outbox, tabs

ACTIONS = ("click", "type", "press", "select", "scroll", "back", "show", "password")
MOVES = ("scroll", "back", "show")
SIGN_IN = frozenset(("log in", "login", "sign in", "signin", "accedi", "entra", "connexion", "se connecter",
                     "anmelden", "einloggen", "iniciar sesion", "iniciar sesión", "entrar"))
KEYS = ("Enter", "Tab", "Escape", "Backspace", "ArrowLeft", "ArrowRight", "ArrowUp",
        "ArrowDown", "PageUp", "PageDown", "Home", "End")
HARMLESS = frozenset("""search next previous back close filter expand collapse refresh cancel
cerca ricerca avanti indietro precedente successivo chiudi filtra annulla
rechercher suivant précédent fermer filtrer annuler
suchen weiter zurück schließen filtern abbrechen
buscar siguiente anterior cerrar filtrar cancelar""".split()) | {
    "show more", "show less", "mostra altro", "mostra meno", "voir plus", "mehr anzeigen", "mostrar más"}
CONSEQUENTIAL = frozenset("""send submit publish pay buy purchase order delete remove confirm accept subscribe unsubscribe
logout save checkout transfer register approve update post sign authorize payment
invia inviare pubblica pubblicare paga pagare acquista compra ordina elimina cancella conferma accetta
iscriviti disiscriviti esci salva registrati approva
envoyer publier payer acheter commander supprimer confirmer accepter abonner désabonner déconnexion enregistrer
senden veröffentlichen bezahlen kaufen bestellen löschen bestätigen akzeptieren abonnieren abmelden speichern
enviar publicar pagar comprar pedir eliminar borrar confirmar aceptar suscribir cancelar guardar salir""".split())
CONSEQUENTIAL_PHRASES = ("log out", "sign out", "sign in", "check out", "buy now",
                         "send message", "abmelden", "se déconnecter", "cerrar sesión")
# A link's address and a headline often hold these words innocently ("/post/12", "Banks sign an order"): in a path only
# the words that name an effect count, and a link's label counts only while it is as short as a button's.
PATH_CONSEQUENTIAL = frozenset("""delete remove logout signout unsubscribe confirm approve accept authorize activate
elimina cancella rimuovi conferma disiscriviti accetta supprimer confirmer löschen bestätigen abmelden eliminar borrar
confirmar""".split())
LINK_WORDS = 3
# The addresses a sign-in goes without a card on: every word of the path is one of these, and one says sign-in. Whatever
# else a path says (/settings, /changepassword) asks, and so does a query that is more than where to go next.
SIGN_IN_PATH = frozenset("""login signin logon session sessions authenticate authentication accedi accesso connexion
anmelden einloggen entrar ingresar""".split())
PATH_AROUND = frozenset("""auth account accounts user users member members web app site index home portal html htm php asp aspx
jsp do en it fr de es pt us uk gb ch at""".split())
NEXT_PAGE = frozenset("""next return returnto returnurl return_to return_url redirect redirectto redirecturl redirect_to
redirect_url continue from goto lang hl locale language ref""".split())
NOT_SIGN_IN = PATH_CONSEQUENTIAL | frozenset("""oauth oauth2 authorise consent grant sudo password reset register signup
checkout payment pay billing transfer purchase order""".split())
# Banks, payments, brokers and exchanges: read only. The words also count at either end of a longer name (mybank, bancaexample).
BANK_WORDS = frozenset("payment payments pagamento pagamenti pay checkout wallet trading".split())
BANK_NAME = re.compile(r"(?:^|[.-])(?:bank|banca|banco|banque|sparkasse)|(?:bank|banking|banca|banco|banque)(?:[.-]|$)")
BANK_HOSTS = tuple("""paypal.com stripe.com wise.com revolut.com chase.com wellsfargo.com bankofamerica.com citi.com
hsbc.com hsbc.co.uk barclays.co.uk ing.com ing.it n26.com intesasanpaolo.com unicredit.it mps.it bper.it credem.it sella.it
bnl.it popso.it creval.it widiba.it hype.it poste.it postepay.it satispay.com nexi.it klarna.com scalapay.com
americanexpress.com degiro.com degiro.it interactivebrokers.com interactivebrokers.ie etoro.com directa.it trading212.com
traderepublic.com binance.com coinbase.com kraken.com""".split())
EDITORS = ("docs.google.com", "sheets.google.com", "notion.so", "figma.com")
TOO_MUCH = "Too much to show. The operator must press it himself."


def normalized(value):
    return unicodedata.normalize("NFKC", str(value or "")).casefold()


def words(value):
    return set(re.findall(r"[^\W_]+", normalized(value)))


def financial(hostname):
    return bool(matches(hostname, BANK_HOSTS) or words(hostname) & BANK_WORDS or BANK_NAME.search(hostname))


def consequential(value):
    value = " ".join(re.findall(r"[^\W_]+", normalized(unquote(str(value or "")))))
    return bool(words(value) & CONSEQUENTIAL or any(re.search(r"(?<!\w)" + re.escape(phrase) + r"(?!\w)", value)
                                                   for phrase in CONSEQUENTIAL_PHRASES))


def sign_in_address(address, page=False):
    """Whether an address is plainly where one signs in. A page may also be the site's first one, with the form on it."""
    parts = urlsplit(address)

    def named(path):
        said = words(re.sub(r"(?<![^\W_])(sign|log)[-_ ]?(in|on)(?![^\W_])", r"\1\2", normalized(unquote(path))))
        return said <= SIGN_IN_PATH | PATH_AROUND and bool(said & SIGN_IN_PATH)

    try:
        query = parse_qsl(parts.query, keep_blank_values=True, strict_parsing=bool(parts.query))
    except ValueError:
        return False
    return ((named(parts.path) or page and parts.path in ("", "/")) and (not parts.fragment or named(parts.fragment))
            and all(name.casefold() in NEXT_PAGE and not words(value) & NOT_SIGN_IN for name, value in query))


def host(url):
    return urlsplit(url).hostname or ""


def origin(url):
    parts = urlsplit(url)
    return (parts.scheme, parts.hostname, parts.port or (443 if parts.scheme == "https" else 80))


def matches(hostname, domains):
    return any(hostname == d or hostname.endswith("." + d) for d in domains)


def decide(facts, action, args, never, account=None):
    """Classify trusted extension facts; an unrecognized action or label is never free."""
    url = facts.get("url", "")
    form = facts.get("form") or {}
    href = facts.get("href")
    if normalized(href).strip().startswith("javascript:"):
        href = None   # a script, not an address: judged as a button
    submitting = facts.get("submits") or action == "press" and args.get("key") == "Enter"
    destination = form.get("action") if submitting or account is not None and action == "click" else None
    try:
        for address in dict.fromkeys(urljoin(url, address) for address in
                                     (url, facts.get("frame_url"), href, destination) if address):
            tabs.openable(address, never)
        if not url:
            return "refuse", "The page address is missing."
        if facts.get("frame_url") and origin(facts["frame_url"]) != origin(url):
            return "refuse", "Only the main frame is reachable."
    except tabs.Refused as e:
        return "refuse", str(e)
    role, tag, kind = (normalized(facts.get(k)) for k in ("role", "tag", "type"))
    label = normalized(facts.get("label")).strip()
    with_account = account is not None or action == "password"
    page_host = host(url)
    dest_host = host(urljoin(url, destination)) if destination else ""
    if with_account:
        if page_host.endswith("..") or dest_host.endswith(".."):
            return "refuse", "The address is not a usable host name."
        page_host, dest_host = page_host.rstrip("."), dest_host.rstrip(".")
    banking = financial(page_host) or bool(dest_host and financial(dest_host))
    if action not in MOVES and (banking or facts.get("page_sensitive_card")):
        return "refuse", "Banking and payment pages are read only."
    if not with_account and action not in MOVES and (facts.get("sensitive") or kind in ("password", "file") or
                                submitting and form.get("sensitive")):
        return "refuse", "The operator must handle sensitive fields and file inputs himself."
    if submitting and form.get("files"):
        return "refuse", "This form carries a file. The operator must send it himself."
    if facts.get("download"):
        return "refuse", "Downloads are unavailable."
    if action in MOVES:
        return "free", "Navigation."
    if facts.get("disabled"):
        return "refuse", "The element is disabled."
    if action not in ACTIONS or action == "press" and args.get("key") not in KEYS:
        return "refuse", "Unsupported browser action."
    if with_account:
        sensitive = facts.get("sensitive")
        secure = urlsplit(url).scheme == "https"
        if sensitive and sensitive != "password" or kind == "file":
            return "refuse", "The operator must handle sensitive fields and file inputs himself."
        if action == "password":
            if account is None or kind != "password" or sensitive != "password" or not facts.get("editable") or not secure:
                return "refuse", "An account password needs an editable HTTPS password field."
            if core.key_allows(account, page_host):
                return "free", "This host is already allowed for the account."
            return "ask", "The operator needs to approve using this password on a new host."
        if action not in ("click", "press") or action == "press" and args.get("key") != "Enter":
            return "refuse", "Use an account to fill a password field or submit a form."
        held = form or facts                     # with no form, a script sends what the page holds
        if (held.get("own") is not True or not secure or form and (not form.get("sensitive") or form.get("files")
                or not destination or urlsplit(urljoin(url, destination)).scheme != "https")):
            return "refuse", "The page must use HTTPS and hold only this account's password in its sensitive fields. " \
                             "If it no longer shows the password, do this without account: he then gets a card."
        if (submitting and form and account["state"] == "registered" and core.key_allows(account, page_host)
                and core.key_allows(account, dest_host)
                and type(form.get("passwords")) is int and form["passwords"] == 1
                and form.get("new_password") is False and facts.get("hidden_mismatch") is False
                and facts.get("shop") is False and sign_in_address(url, page=True)
                and sign_in_address(urljoin(url, destination)) and label in SIGN_IN
                and normalized(facts.get("text")).strip() in SIGN_IN):
            return "free", "Sign-in with this registered account."
        return "ask", "The operator needs to approve this use of the account password."
    if facts.get("page_password"):
        # Whatever it is called, a script can send the password at this click or key, and create an account with it.
        return "ask", "A password is filled in on this page."
    # An address on this same page (href="#") goes nowhere: a script answers the click, so it is judged as a button.
    link = action == "click" and urlsplit(href or "").scheme in ("http", "https") and not facts.get("submits") \
        and href.split("#")[0] != url.split("#")[0] \
        and role in ("", "link")
    # What a screen reader hears and what the operator would see can differ: either one can ask for the card.
    named = any(consequential(name) and not (link and len(re.findall(r"[^\W_]+", name)) > LINK_WORDS)
                for name in (label, normalized(facts.get("text")).strip()))
    address = urlsplit(href or "")
    if named or role == "switch" or words(unquote(address.path + " " + address.query)) & PATH_CONSEQUENTIAL \
            or submitting and consequential(urlsplit(form.get("action") or "").path):
        return "ask", "This may change something on the site."
    search = facts.get("search")
    # Where something is sold, only looking around is free: following a link, searching, filling in.
    if facts.get("shop") is not False and action == "click" and not link and not (facts.get("submits") and search):
        return "ask", "This page sells something: even a harmless name may be a step of buying."
    rules = (
        (action == "press" and args.get("key") != "Enter", "Navigation key."),
        (action == "press" and search, "Search."),
        (action == "type" and facts.get("editable") and not (matches(host(url), EDITORS) and not facts.get("in_form")), "Ordinary field."),
        (action == "select" and tag == "select", "Ordinary selection."),
        (action == "click" and facts.get("submits") and search and normalized(form.get("method")) == "get", "GET search."),
        (action == "click" and not facts.get("submits") and (
            role in ("tab", "combobox", "option") or facts.get("popup") or
            facts.get("toggle") and facts.get("in_form") or link or
            label in HARMLESS and (role == "button" or tag == "button" or kind == "button")), "Ordinary navigation or control."),
    )
    for allowed, why in rules:
        if allowed:
            return "free", why
    return "ask", "The operator needs to approve this action."


def refused_text(result):
    text = ""
    if result.get("blocked"):
        text += " The browser refused what the site then tried: a form request, a password in an address, a download or a file picker."
    if result.get("differs"):
        text += " The field does not hold exactly that text: the site changed or refused it. Look before going on."
    if result.get("downloaded"):
        text += " The page made a file, which the browser may have saved in the operator's downloads."
    return text


def outline_text(row):
    """A page's outline as short lines: `#12 button "Search"`, with text and headings as they come."""
    lines = [f"Title: {row.get('title', '')}", f"Address: {row['url']}", ""]
    for item in row.get("outline", []):
        if "ref" not in item:
            lines.append(" ".join(str(item.get("text", "")).split()))
            continue
        marks = [f"{key}={json.dumps(item[key], ensure_ascii=False)}" for key in ("value", "checked", "expanded", "disabled")
                 if key in item]
        lines.append(" ".join([f"#{item['ref']}", str(item.get("role", "")),
                               json.dumps(item.get("name", ""), ensure_ascii=False), *marks]))
    if row.get("truncated"):
        lines.append("(The page is longer than this.)")
    return "\n".join(lines)


def requested(name, asked, said, row, action):
    from . import metrics, orders
    prompt = json.dumps({"operator messages": said, "words the agent relies on": asked,
                         "host": host(row["url"]), "action": action}, ensure_ascii=False)
    try:
        verdict = orders._verdict(name, "Does the operator explicitly ask to act in an open browser tab, and does nothing he "
                                 "wrote point to a site other than this host? Read his messages whole, "
                                 "since the words the agent relies on may leave out a condition or a refusal. "
                                 "If unclear, answer allowed=false.", prompt, orders.REQUEST_SCHEMA, metrics.own_models(name))
        return verdict["allowed"]
    except Exception:
        return False


def with_typed(tab, facts):
    """The facts, with a password the page may still hold though no field shows it (a step that follows another)."""
    return {**facts, "page_password": True} if tabs.typed(tab, facts.get("doc")) else facts


def guards(tab, action, args, facts):
    """What the browser must hold the page to, at an approved action beside a filled password: only one host gets a form,
    or none when the action only fills something in, and SHAFT's own password goes in no address."""
    if not facts.get("page_password"):
        return {}
    sends = action == "click" or action == "press" and args.get("key") == "Enter"
    address = facts.get("href") or (facts.get("form") or {}).get("action") or facts["url"]
    address = urljoin(facts["url"], address)
    out = {"destination": host(address if urlsplit(address).scheme == "https" else facts["url"]).rstrip(".") if sends else ""}
    if held := tabs.typed(tab, facts.get("doc")):
        if entry := accounts.get(core.instance_root(held[0]), held[1]):
            out["hide"] = entry["password"]
    return out


def card_text(facts, action, args, account=None):
    form = facts.get("form") or {}
    submitting = facts.get("submits") or action == "press" and args.get("key") == "Enter"
    target = form.get("action") if submitting or account is not None and action == "click" else facts.get("href")

    def shown(value):
        return action_ticket.map_hidden(json.dumps(value, ensure_ascii=False), lambda c: "\\u007f" if c == "\x7f" else json.dumps(c)[1:-1])

    lines = [f"Site: {shown(host(facts['url']))}", f"Page: {shown(facts.get('title', ''))}",
             f"Action: {action} {shown(facts.get('label') or '(unnamed element)')}"]
    if account is not None:
        lines += [f"Account: {shown(args['account'])} · User name: {shown(account['username'])}",
                  "Password: (hidden). SHAFT made it and keeps it in Keys."]
        if action == "password" and not core.key_allows(account, host(facts["url"])):
            lines.append(f"Password made for {shown(account['hosts'][0])}. New host: {shown(host(facts['url']))}.")
        if not form:
            lines.append("This page has no form: its own script sends the password, and does not say where.")
    elif facts.get("page_password"):
        lines.append("A password is filled in on this page: the site may send it, and may create or change an account.")
    if facts.get("text") and facts["text"] != facts.get("label"):
        lines.append(f"Text on it: {shown(facts['text'])}")
    if target:
        address = urljoin(facts["url"], target)
        if urlsplit(address).scheme in ("http", "https"):
            lines.append(f"Destination: {shown(address)}")
    for key in ("text", "key", "option"):
        if args.get(key):
            action_ticket.check_hidden(args[key], key, refused=tabs.Refused)
            if key != "text":
                lines.append(f"{key}: {shown(args[key])}")
    for field in facts.get("fields", []):
        lines.append(f"{shown(field.get('label', ''))}: {shown(field.get('value', ''))}")
    if facts.get("select"):
        lines.append(f"Selected option: {shown(facts['select'])}")
    if facts.get("hidden_fields"):
        lines.append(f"Hidden fields: {facts['hidden_fields']} (values not shown)")
    body = action_ticket.block("\n".join(lines))
    # What is typed stands alone, letter for letter: among the page's lines it could pass for one of them.
    typed = f"\n\nText to enter:\n\n{action_ticket.block(args['text'])}" if args.get("text") else ""
    text = f"Browser action requested. The page wrote the names and values below.\n\n{body}{typed}\n\nDo it as you?"
    if facts.get("fields_more") or any(f.get("cut") for f in facts.get("fields", [])) or len(text) > 7000:
        raise tabs.Refused(TOO_MUCH)
    return text


def account_entry(root, name):
    entry = accounts.get(root, name)
    if entry is None:
        raise tabs.Refused("This instance has no usable account with that name.")
    return entry


def account_wire(op, args, entry, timeout):
    try:
        return tabs.call(op, {**args, "secret": entry["password"]}, timeout=timeout)
    except tabs.ActionError:
        raise
    except tabs.Refused as e:
        raise tabs.Refused(accounts.mask(str(e), (entry["password"],))) from None
    except Exception:
        if op == "act":
            raise tabs.ActionError("unknown") from None
        raise tabs.Refused("The browser could not check the account password field.") from None


def account_dispatch(root, args, entry, facts):
    name = args["account"]
    current = account_entry(root, name)
    if not accounts.same(entry, current):
        raise tabs.ActionError("changed")
    verdict, why = decide(facts, args["action"], args, args["never"], accounts.shown(current))
    if verdict == "refuse" or verdict == "ask" and not args["approved"]:
        raise tabs.Refused(why)
    if args["action"] == "password":
        try:
            if verdict == "ask":
                accounts.allow_host(root, name, host(facts["url"]), expected=current)
            accounts.mark_used(root, name, expected=current)
            tabs.set_typed(args["who"], args["tab"], name, facts.get("doc"))
        except KeyError:
            raise tabs.ActionError("changed") from None
        args = {**args, "approved": False}   # the card approved the host, not a form the page sends as it is filled in
    elif verdict == "free":
        # A sign-in allowed by policy can pass the extension's form request guard.
        args = {**args, "approved": True}
    if args["action"] != "password":
        # Only the host that was judged, or shown on the card, may get the form: a redirect would carry it elsewhere.
        args = {**args, "destination": host(urljoin(facts["url"], (facts.get("form") or {}).get("action") or "")).rstrip(".")}
    result = account_wire("act", args, current, timeout=40)
    if args["action"] != "password" and result.get("done") and not result.get("blocked"):
        tabs.set_typed(args["who"], args["tab"], None, None)
    return result


def remember_result(name, tab, talk, facts, result):
    """Record where the action left the tab, and say which tabs it opened."""
    mine = []
    control = tabs.controls(name).get(tab, {})
    if control.get("opened") or origin(result["url"]) == origin(facts["url"]):
        tabs.remember(name, tab, talk, result["url"])
    if result.get("opened"):
        prefix = tab.split("/")[0]
        handles = {f"{prefix}/{number}" for number in result["opened"] if type(number) is int}
        never = core.browser_tabs_settings(name)["never"]
        for row in tabs.call("tabs", {"never": never})["tabs"]:
            if row["handle"] in handles:
                try:
                    tabs.openable(row["url"], never)
                except tabs.Refused:
                    continue
                tabs.remember(name, row["handle"], talk, row["url"], opened=True)
                mine.append(row["handle"])
    return f" It opened {', '.join(mine)} in the background." if mine else ""


def execute(name, draft, picked, other=None):
    """Claim once before dispatch. A lost answer never causes another dispatch."""
    if picked == [0] and other:
        raise ValueError("Do it cannot include extra text.")
    with outbox._locked(name):
        rows = outbox._load(name)
        row = next(d for d in rows if d["id"] == draft["id"])
        if row["state"] == "running":
            if time.time() - row["started"] > 90:
                row.update(state="unknown", outcome="Outcome unknown. Check on the site.")
                outbox._save(name, rows)
            return row.get("outcome", "Action is already running. Check on the site.")
        if row["state"] != "pending":
            return row["outcome"]
        if picked != [0]:
            row.update(state="discarded", outcome="Nothing done. Browser action discarded.")
        elif (datetime.now() - datetime.fromisoformat(row["created"])).total_seconds() > 3600:
            row.update(state="failed", outcome="Nothing done. Approval expired; look again.")
        else:
            row.update(state="running", started=time.time())
        outbox._save(name, rows)
    if row["state"] != "running":
        return row["outcome"]
    act = row["act"]
    grant = core.browser_tabs_settings(name)
    state = "failed"
    passwords = {}
    try:
        if not grant["act"]:
            raise tabs.Refused("Browser action grant is off.")
        root = core.instance_root(name)
        passwords = accounts.passwords(root)
        facts = act["facts"]
        wire = {**act["args"], "tab": act["tab"], "action": act["action"], "run": row["id"], "who": name,
                "never": grant["never"]}
        entry = None
        if account := wire.get("account"):
            if tabs.foreign(name, act["tab"]):
                raise tabs.Refused("Another instance opened this tab.")
            entry = account_entry(root, account)
            if entry["created"] != act.get("account_created"):   # deleted and made again under the card
                raise tabs.ActionError("changed")
            passwords[entry["password"]] = account
            checked = account_wire("facts", wire, entry, timeout=30)
            facts = with_typed(act["tab"], checked["facts"])
            if checked["digest"] != act["digest"] or origin(facts["url"]) != origin(act["facts"]["url"]):
                raise tabs.ActionError("changed")
        metadata = accounts.shown(entry) if entry is not None else None
        verdict, why = decide(facts, act["action"], act["args"], grant["never"], metadata)
        if verdict == "refuse":
            raise tabs.Refused(why)
        if metadata is not None:
            body = card_text(accounts.mask(facts, passwords), act["action"], act["args"], accounts.mask(metadata, passwords))
            if accounts.mask(body, passwords) != row["text"]:
                raise tabs.ActionError("changed")
        if core.browser_tabs_settings(name) != grant:
            raise tabs.Refused("Browser access changed. Look again.")
        wire.update(digest=act["digest"], approved=True)
        result = (account_dispatch(root, wire, entry, facts) if entry is not None
                  else tabs.call("act", {**wire, **guards(act["tab"], act["action"], act["args"], facts)}, timeout=40))
        if not result.get("done"):
            raise tabs.ActionError("unknown")
        state, outcome = "done", "Browser action done. Look again."
        submits = act["action"] in ("click", "press")   # with an account, press is only Enter
        if entry is not None and submits and not result.get("blocked"):
            try:
                accounts.mark_registered(root, account, expected=entry)
            except (KeyError, OSError, ValueError):
                outcome += " The account could not be marked registered."
        try:
            outcome += remember_result(name, act["tab"], row["talk"], accounts.mask(facts, passwords),
                                       accounts.mask(result, passwords))
        except (tabs.Refused, OSError, ValueError, KeyError):
            outcome += " The new tab state could not be recorded."
        if result.get("dialog"):
            dialog = accounts.mask(result["dialog"], passwords)
            outcome += (" The site opened a dialog which was dismissed. The operator must handle it himself. "
                        "Dialog written by the site: " + json.dumps(dialog, ensure_ascii=False))
        outcome += refused_text(result)
    except tabs.ActionError as e:
        state = "unknown" if e.code == "unknown" else "failed"
        outcome = "Outcome unknown. Check on the site." if state == "unknown" else f"Nothing done. {e} Look again."
    except tabs.Refused as e:
        outcome = f"Nothing done. {e} Look again."
    except Exception:
        state, outcome = "unknown", "Outcome unknown. Check on the site."
    except SystemExit:
        outcome = "Nothing done. This instance is gone."
    outcome = accounts.mask(outcome, passwords)
    outbox.update(name, row["id"], state=state, outcome=outcome)
    return outcome
