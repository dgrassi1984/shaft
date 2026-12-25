"""What SHAFT's screens and explicit decisions can tell the next reply."""
from . import artifacts, core, doc_comments, docs, opconfig, page_seen, prompt_text, questions, web_chat, web_seen

HEADER = ("Progress signals from the operator's SHAFT apps only. Shown does not mean read. Opened does not mean read or "
          "approved. Anything not listed is unknown.")
SHOWN = 8        # answers, and pages, told of at most


def _pages(turns: list[dict]) -> list[tuple[str, str]]:
    pages = []
    for turn in reversed(turns):
        if turn.get("retried"):
            continue
        for kind, key in (("docs", "path"), ("artifacts", "slug")):
            for page in turn.get(kind) or []:
                item = (kind, page[key])
                if item not in pages:
                    pages.append(item)
                    if len(pages) == SHOWN:
                        return pages
    return pages


def _answer_lines(turns: list[dict], rows: list[dict], mark: dict | None, aloud) -> list[str]:
    """Answers no screen has shown; one given to a spoken turn (`aloud`) was heard, or says where it was cut."""
    if not mark or not (since := mark.get("last") or mark.get("at")):
        return []
    count = 0
    lines = []
    turns = [{**t, "aloud": aloud(t["k"])} for t in turns]
    for turn in web_chat.in_time(turns, rows, lambda item: item["ts"]):
        if turn.get("role") == "user" or (not turn.get("retried") and web_chat.empty_stopped_reply(turn)):
            continue
        if turn["ts"] == since:
            count += 1     # retried placeholders count toward the feed's mark too
        if "k" in turn and not turn.get("retried") and not turn["aloud"] and web_seen._beyond(turn["ts"], count, since, mark.get("last_count")):
            lines.append(f"- Answer at {turn['ts']} (turn {turn['k']}): no device has shown it yet.")
    return lines[-SHOWN:]


def _page_lines(name: str, pages: list[tuple[str, str]]) -> list[str]:
    opened = page_seen.openings(name) if pages else {}
    lines = []
    for kind, item in pages:
        if (version := opened.get(kind, {}).get(item)) is None:
            continue
        if kind == "docs":
            current = docs.digest(name, item)
        else:
            summary = artifacts.summary(name, item)
            current = summary["version"] if summary else None
        if current is None:
            state = "current version unknown"
        elif current == version:
            state = "opened at its current version"
        else:
            state = "changed since it was last opened"
        lines.append(f"- {kind} {prompt_text.one_line(item)}: {state}.")
    return lines


def _question_lines(rows: list[dict]) -> list[str]:
    proposed = [m for m in rows if m.get("kind") == "question" and m.get("choices")]
    answers = questions.answers() if proposed else {}
    lines = []
    for question in proposed:
        answer = answers.get(question["file"], {}).get("answer")
        if answer is not None:
            labels = [question["choices"]["options"][i]["label"] for i in answer["picked"]]
            if answer.get("other"):
                labels.append(answer["other"])
            state = "explicitly answered: " + ", ".join(prompt_text.one_line(label) for label in labels)
        elif question.get("read") is False:
            state = "waiting for an answer"
        else:
            continue
        lines.append(f"- Question {prompt_text.one_line(question['text'][:160])}: {state}.")
    return lines


def _suggestion_lines(name: str, eligible: set[str], pages: list[tuple[str, str]]) -> list[str]:
    documents = {item for kind, item in pages if kind == "docs"}
    lines = []
    for thread in doc_comments.threads(name) if documents else []:
        if thread["doc"] not in documents:
            continue
        for post in thread["posts"]:
            if post["by"] != name or post.get("turn") not in eligible:
                continue
            for n, suggestion in enumerate(post.get("suggestions") or []):
                state = {"open": "waiting for a decision", "accepted": "explicitly accepted",
                         "rejected": "explicitly rejected"}[suggestion["state"]]
                lines.append(f"- Suggested edit {thread['id']} #{n} on {prompt_text.one_line(thread['doc'])}: {state}.")
    return lines


def block(name: str, chat: dict) -> str:
    """A reply's progress note. Missing marks convey no information."""
    try:
        if core.instance_config(name).get("READING_PROGRESS", opconfig.VOICE_DEFAULTS["READING_PROGRESS"]) != "on":
            return ""
        clear = web_chat._last_clear(chat)
        turns = [{**t, "k": k} for k, t in enumerate(chat.get("turns") or [])
                 if not t.get("hidden") and not t.get("reaction_only")
                 and (not clear or k >= clear["turn"])]
        replies = [t for t in turns if t["role"] == "assistant"]

        def aloud(k: int) -> bool:
            asked = next((t for t in reversed(chat["turns"][:k]) if t["role"] == "user"), {})
            return asked.get("via") == "voice"
        mark = web_seen.shared_mark(name, "from" if web_chat.is_from(chat) else chat["id"]) if replies else None
        pages = _pages(replies)
        eligible = {f"{chat['id']}#{t['k']}" for t in replies if not t.get("retried")}
        rows = [m for m in web_chat.sent_during(name, chat, chat.get("state") == "ended")
                if m.get("to") == "operator" and (not clear or web_chat._after(m, clear))]
        lines = (_answer_lines(turns, rows, mark, aloud) + _page_lines(name, pages) + _question_lines(rows)
                 + _suggestion_lines(name, eligible, pages))
        return "\n".join([HEADER, *lines]) if lines else ""
    except (Exception, SystemExit) as e:
        try:
            core.log(f"{name}: could not read reply progress: {e}")
        except OSError:
            pass
        return ""
