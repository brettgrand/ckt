"""Add terminal colors to YAML, without changing anything else about it."""

import re

import typer
import yaml

# The C loader is many times faster, but it is optional in PyYAML.
LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)

_KEY = {"fg": "cyan"}
_TOP_KEY = {"fg": "cyan", "bold": True}
_LINK = {"fg": "blue", "underline": True}
_TEXT = {"fg": "green"}
_LITERAL = {"fg": "yellow"}
_REFERENCE = {"fg": "magenta"}
_COMMENT = {"fg": "bright_black"}

_LINK_PATTERN = re.compile(r"[a-z+]+://|git@|ppa:")
_LITERAL_PATTERN = re.compile(r"true|false|null|~|[-+]?[0-9]+(\.[0-9]+)?", re.IGNORECASE)


def highlight(text: str) -> str:
    """Color keys, links, other text, booleans and numbers, references, and comments."""
    parts = []
    position = 0
    previous = None
    for token in yaml.scan(text, Loader=LOADER):
        style = _choose_style(token, previous)
        previous = token
        if style:
            start, end = token.start_mark.index, token.end_mark.index
            parts += [_color_comments(text[position:start]), typer.style(text[start:end], **style)]
            position = end
    return "".join([*parts, _color_comments(text[position:])])


def _choose_style(token: yaml.Token, previous: yaml.Token | None) -> dict | None:
    if isinstance(token, yaml.AnchorToken | yaml.AliasToken):
        return _REFERENCE
    if not isinstance(token, yaml.ScalarToken):
        return None
    if isinstance(previous, yaml.KeyToken):
        return _KEY if token.start_mark.column else _TOP_KEY
    if _LINK_PATTERN.match(token.value):
        return _LINK
    # In quotes, these are text.
    if token.plain and _LITERAL_PATTERN.fullmatch(token.value):
        return _LITERAL
    return _TEXT


def _color_comments(text: str) -> str:
    """Color the comments in the text between scalars, where "#" cannot be anything else."""
    return re.sub("#.*", lambda match: typer.style(match[0], **_COMMENT), text)
