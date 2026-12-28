"""The screen an operator used for one message."""
import json

SCREENS = ("carplay", "watch", "iphone", "ipad", "mac", "android", "web", "web_phone", "unknown")
CAPABILITIES = ("cards", "documents", "directions")
UNKNOWN = {"on": "unknown"}
MAX_BYTES = 1024


def _bad_constant(value: str) -> None:
    raise ValueError(f"{value} is not JSON")


def parse(raw: str | dict | None) -> dict:
    """Keep only the screen and known capabilities. A bad value never stops delivery."""
    try:
        if isinstance(raw, dict):
            wire = json.dumps(raw, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        elif isinstance(raw, str):
            wire = raw
        else:
            return dict(UNKNOWN)
        if len(wire) > MAX_BYTES or len(wire.encode()) > MAX_BYTES:
            return dict(UNKNOWN)
        data = json.loads(wire, parse_constant=_bad_constant) if isinstance(raw, str) else raw
    except (ValueError, TypeError, RecursionError):
        return dict(UNKNOWN)
    if not isinstance(data, dict) or data.get("on") not in SCREENS or data["on"] == "unknown":
        return dict(UNKNOWN)
    result = {"on": data["on"]}
    if isinstance(can := data.get("can"), list):
        result["can"] = list(dict.fromkeys(cap for cap in can if cap in CAPABILITIES))
    return result


def web(user_agent: str | None) -> dict:
    return {"on": "web_phone" if "Mobi" in (user_agent or "") else "web", "can": list(CAPABILITIES)}


def of_platform(platform: str) -> dict:
    """The screen of a paired device, for a request that names none (a warm-up). An iPhone also carries the car's and the
    Watch's; which of its screens it is matters to no caller."""
    return {"on": {"ios": "iphone", "macos": "mac", "android": "android"}.get(platform, "unknown")}
