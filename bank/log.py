"""One line per hop, so the audience can follow the flow. Tokens are never logged."""
import sys


def hop(who: str, what: str) -> None:
    print(f"[{who}] {what}", file=sys.stderr, flush=True)
