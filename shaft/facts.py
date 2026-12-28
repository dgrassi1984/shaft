"""The facts.md line format, shared by writes, prompts and the search corpus."""
import re
from datetime import date

FACTS_MAX_CHARS = 6000     # what a consolidation in my sleep brings them down to
FACTS_SHOWN_CHARS = 9000   # what a prompt shows: room for the facts of a day, so the oldest rules stay in view until I sleep
FACT_LINE = re.compile(r"^- \[\d{4}-\d{2}-\d{2}(?: \d{2}:\d{2})?\] \S")
# Sources can contain ")" and retired lines can have evidence after the source.
SOURCE = re.compile(r" \(src: (.+?)\)(?=\s*$| \(superseded by \[)", re.M)
DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
UNTIL = re.compile(r" \(until: (" + DATE.pattern + r")\)$")


def parse_date(value: str) -> date:
    if not isinstance(value, str) or not DATE.fullmatch(value):
        raise ValueError(value)
    return date.fromisoformat(value)


def fact_until(line: str) -> date | None:
    if FACT_LINE.match(line) and (source := SOURCE.search(line)):
        if match := UNTIL.search(line, 0, source.start()):
            try:
                return parse_date(match[1])
            except ValueError:
                pass   # a malformed tag is never a reason to expire a fact
    return None


def expired(line: str, today: date) -> bool:
    until = fact_until(line)
    return until is not None and until < today


def active_size(text: str, today: date) -> int:
    """Count fact lines and their separators, as rewrite_facts counts its list."""
    return len("\n".join(line for line in text.splitlines() if FACT_LINE.match(line) and not expired(line, today)))
