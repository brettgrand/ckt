"""Show parts of kernel-series.yaml as they are written, including comments."""

import textwrap
from collections import defaultdict
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import yaml
from git_ckt import output
from git_ckt.errors import CktError, SeriesNotFoundError
from git_ckt.series import KERNEL_SERIES_URL

from ckt.download import fetch
from ckt.highlight import LOADER

# The key and value of each field of a record, by name.
type _Fields = dict[str, tuple[yaml.Node, yaml.Node]]

# The key and fields of each series, by version.
type _Records = dict[str, tuple[yaml.Node, _Fields]]


def read(path: Path | None = None) -> str:
    """Return the published kernel-series.yaml, or a local copy."""
    location = _location(path)
    output.verbose(f"Reading {location}.")
    if not path:
        return fetch(KERNEL_SERIES_URL)
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as e:
        raise CktError(f"cannot read {location}: {e}") from e


def extract(content: str, series: str, kernel: str, path: Path | None = None) -> str:
    """Return the entry of a kernel, with its aliases filled in.

    Takes the version or codename of the series. The path is only for error messages.
    """
    text, records = _parse(content, path)
    _, fields = _find_series(records, series, path)
    sources = _entries(fields["sources"][1]) if "sources" in fields else {}
    found = sources.get(kernel) or sources.get(f"linux-{kernel}")
    if not found:
        codename = fields["codename"][1].value
        raise CktError(f'cannot find kernel "{kernel}" in {codename}')
    return text.entry(found[0].start_mark.line) + "\n"


def summarize(content: str, series: str | None = None, path: Path | None = None) -> str:
    """Return the fields of a series, or of all, with only the names of their kernels."""
    text, records = _parse(content, path)
    summaries = []
    for key, fields in [_find_series(records, series, path)] if series else records.values():
        lines = [f"{text.line(key.start_mark.line)}\n"]
        for name, (field, value) in fields.items():
            kernels = _entries(value) if name == "sources" else {}
            if kernels:
                lines += ["  sources:\n", *(f"    - {kernel}\n" for kernel in kernels)]
            else:
                lines.append(textwrap.indent(text.entry(field.start_mark.line), "  ") + "\n")
        summaries.append("".join(lines))
    return "\n".join(summaries)


def shorten_blackouts(text: str, now: datetime | None = None) -> str:
    """Leave only one date range in each list of deployment blackouts.

    That is the one in progress, or else the next one, or else the last one.
    """
    now = now or datetime.now(UTC)
    lines = text.splitlines(keepends=True)
    dropped = set()
    for blackouts in _find_blackouts(yaml.compose(text, Loader=LOADER)):
        try:
            ranges = [
                [datetime.strptime(d.value, "%Y-%m-%d %H:%M").replace(tzinfo=UTC) for d in r.value]
                for r in blackouts.value
            ]
            choices = [(start, end, number) for number, (start, end) in enumerate(ranges)]
        except (ValueError, TypeError, AttributeError):
            output.warning("cannot read the dates of a deployment blackout, showing all of them")
            continue
        remaining = [c for c in choices if c[1] > now]
        chosen = min(remaining) if remaining else max(choices, key=lambda c: c[1])
        kept = blackouts.value[chosen[2]]
        first, last = blackouts.value[0], blackouts.value[-1]
        dropped |= set(range(first.start_mark.line, last.end_mark.line + 1))
        dropped -= set(range(kept.start_mark.line, kept.end_mark.line + 1))
    return "".join(line for number, line in enumerate(lines) if number not in dropped)


def _find_blackouts(node: yaml.Node) -> Iterator[yaml.SequenceNode]:
    if isinstance(node, yaml.MappingNode):
        for key, value in node.value:
            is_list = isinstance(value, yaml.SequenceNode) and not value.flow_style
            if key.value == "deployment-blackout" and is_list and value.value:
                yield value
            else:
                yield from _find_blackouts(value)
    elif isinstance(node, yaml.SequenceNode):
        for item in node.value:
            yield from _find_blackouts(item)


def _location(path: Path | None) -> str:
    return str(path) if path else KERNEL_SERIES_URL


def _parse(content: str, path: Path | None) -> tuple["_Text", _Records]:
    """Return the text, and the key and fields of each series by version."""
    location = _location(path)
    try:
        root = yaml.compose(content, Loader=LOADER)
        if not isinstance(root, yaml.MappingNode):
            raise CktError(f"cannot parse {location}: not a kernel series file")
        text = _Text(content)
    except yaml.YAMLError as e:
        raise CktError(f"cannot parse {location}: {e}") from e
    records = {
        version: (key, _entries(record)) for version, (key, record) in _entries(root).items()
    }
    # The top-level "defaults" record is not a series and has no codename.
    return text, {version: r for version, r in records.items() if "codename" in r[1]}


def _find_series(records: _Records, series: str, path: Path | None) -> tuple[yaml.Node, _Fields]:
    for version, (key, fields) in records.items():
        if series in (version, fields["codename"][1].value):
            return key, fields
    raise SeriesNotFoundError(f'cannot find series "{series}" in {_location(path)}')


def _entries(node: yaml.Node) -> _Fields:
    if not isinstance(node, yaml.MappingNode):
        return {}
    return {key.value: (key, value) for key, value in node.value}


class _Text:
    """The lines of a YAML file, and where its anchors and aliases are."""

    def __init__(self, content: str) -> None:
        self._lines = content.splitlines()
        self._aliases: dict[int, list[yaml.AliasEvent]] = defaultdict(list)
        # The value of each anchor: its text, or the line before it if it is a block.
        self._anchors: dict[str, str | int] = {}
        # The anchor and start of each collection that has not ended yet.
        open_collections: list[tuple[str | None, int]] = []

        for event in yaml.parse(content, Loader=LOADER):
            if isinstance(event, yaml.AliasEvent):
                self._aliases[event.start_mark.line].append(event)
            elif isinstance(event, yaml.CollectionStartEvent):
                anchor, start = event.anchor, event.start_mark
                if anchor and not event.flow_style:
                    self._anchors[anchor] = start.line
                    anchor = None
                open_collections.append((anchor, start.index))
            elif isinstance(event, yaml.CollectionEndEvent | yaml.ScalarEvent):
                if isinstance(event, yaml.ScalarEvent):
                    anchor, first = event.anchor, event.start_mark.index
                else:
                    anchor, first = open_collections.pop()
                if anchor:
                    value = content[first : event.end_mark.index]
                    self._anchors[anchor] = value.removeprefix(f"&{anchor}").strip()

    def line(self, number: int) -> str:
        return self._lines[number]

    def entry(self, first: int) -> str:
        """Return the entry that starts at a line, without the indentation that it shares."""
        return self._fill(first, self._find_end(first))

    def _find_end(self, first: int) -> int:
        """Return the line after an entry."""
        indent = _indentation(self._lines[first])
        end = first + 1
        for number in range(end, len(self._lines)):
            line = self._lines[number]
            text = line.lstrip()
            if not text:
                continue
            # Comments can have any indentation. The last ones belong to the next entry, unless
            # they are nested in this one.
            if _indentation(line) > indent:
                end = number + 1
            elif not text.startswith("#"):
                break
        return end

    def _fill(self, first: int, end: int) -> str:
        """Return lines with their aliases replaced by the values."""
        lines = []
        for number in range(first, end):
            line = self._lines[number]
            block = ""
            for alias in reversed(self._aliases.get(number, [])):
                before = line[: alias.start_mark.column]
                after = line[alias.end_mark.column :]
                value = self._anchors[alias.anchor]
                if isinstance(value, str):
                    line = before + value + after
                elif not after.strip() or after.lstrip().startswith("#"):
                    # Say where it is from, as changing it there affects other kernels too.
                    line = f"{before.rstrip()}{after.rstrip()}  # from *{alias.anchor}"
                    body = self._fill(value + 1, self._find_end(value))
                    # Below a key, or in place of the alias in a list.
                    indent = len(before) - len(before.lstrip(" -"))
                    nested = 2 if before.rstrip().endswith(":") else 0
                    block = textwrap.indent(body, " " * (indent + nested))
            lines += [line, block] if block else [line]
        return textwrap.dedent("\n".join(lines))


def _indentation(line: str) -> int:
    return len(line) - len(line.lstrip())
