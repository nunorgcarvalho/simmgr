"""Paths into a study spec (integration design, sections 2.3 and 6.3).

A path is dotted, with ``[i]`` for a list position (negative counts from the end) and
``[field=value]`` for the one list item whose ``field`` is ``value`` (compared as text)::

    population.founders.n
    population.schedule[1].mating.assortment.r
    population.traits.y.components[name=A].var

This module only knows nested dicts and lists, so it works for any tool's spec. Keys may
contain letters, digits, ``_`` and ``-``; a key that contains a dot cannot be addressed.
"""

from __future__ import annotations

import copy
import re
from typing import Any, Callable, NamedTuple


class PathError(ValueError):
    """A malformed path, or a path that does not lead anywhere in a given spec."""


class Key(NamedTuple):
    name: str


class Index(NamedTuple):
    position: int


class Select(NamedTuple):
    field: str
    value: str


Token = Key | Index | Select

_KEY = re.compile(r"[A-Za-z0-9_\-]+")
_BRACKET = re.compile(r"\[([^\[\]]*)\]")
_INDEX = re.compile(r"-?\d+$")
_SELECT = re.compile(r"([A-Za-z0-9_\-]+)=(.+)$")


def parse_path(path: str) -> tuple[Token, ...]:
    if not isinstance(path, str) or not path:
        raise PathError(f"a path must be a non-empty string, got {path!r}")
    tokens: list[Token] = []
    pos = 0
    expect_key = True
    while pos < len(path):
        if path[pos] == "[":
            match = _BRACKET.match(path, pos)
            if match is None or not tokens:
                raise PathError(f"malformed path {path!r} at position {pos}")
            inner = match.group(1)
            if _INDEX.match(inner):
                tokens.append(Index(int(inner)))
            elif _SELECT.match(inner):
                field, value = _SELECT.match(inner).groups()  # type: ignore[union-attr]
                tokens.append(Select(field, value))
            else:
                raise PathError(f"bracket {match.group(0)!r} in path {path!r} must be [i] or [field=value]")
            pos = match.end()
            expect_key = False
            continue
        if path[pos] == ".":
            if expect_key or not tokens:
                raise PathError(f"malformed path {path!r}: empty key at position {pos}")
            pos += 1
            expect_key = True
            if pos >= len(path):
                raise PathError(f"malformed path {path!r}: it ends with a dot")
        elif tokens and not expect_key:
            raise PathError(f"malformed path {path!r}: expected '.' or '[' at position {pos}")
        match = _KEY.match(path, pos)
        if match is None:
            raise PathError(f"malformed path {path!r}: expected a key at position {pos}")
        tokens.append(Key(match.group(0)))
        pos = match.end()
        expect_key = False
    return tuple(tokens)


def format_path(tokens: tuple[Token, ...]) -> str:
    out = ""
    for token in tokens:
        if isinstance(token, Key):
            out += ("." if out else "") + token.name
        elif isinstance(token, Index):
            out += f"[{token.position}]"
        else:
            out += f"[{token.field}={token.value}]"
    return out


def _step(node: Any, token: Token) -> tuple[Any, Any]:
    """One step; returns ``(child, handle)`` where ``handle`` is the key or list position."""
    if isinstance(token, Key):
        if not isinstance(node, dict):
            raise PathError(f"cannot take key {token.name!r} of a {_kind(node)}")
        if token.name not in node:
            raise PathError(f"no key {token.name!r} (available: {sorted(node)})")
        return node[token.name], token.name
    if not isinstance(node, list):
        raise PathError(f"cannot index a {_kind(node)} with a list position or selector")
    if isinstance(token, Index):
        if not -len(node) <= token.position < len(node):
            raise PathError(f"list position {token.position} is out of range (the list has {len(node)} items)")
        position = token.position % len(node)
        return node[position], position
    hits = [i for i, item in enumerate(node) if isinstance(item, dict) and token.field in item and str(item[token.field]) == token.value]
    if not hits:
        raise PathError(f"no list item with {token.field}={token.value}")
    if len(hits) > 1:
        raise PathError(f"{len(hits)} list items have {token.field}={token.value}; the selector must be unique")
    return node[hits[0]], hits[0]


def _kind(node: Any) -> str:
    return "null" if node is None else type(node).__name__


def resolve(spec: Any, path: str | tuple[Token, ...]) -> Any:
    """The value at ``path``; ``PathError`` (naming the failing step) if it does not exist."""
    tokens = parse_path(path) if isinstance(path, str) else path
    node = spec
    for depth, token in enumerate(tokens):
        try:
            node, _ = _step(node, token)
        except PathError as exc:
            raise PathError(f"path {format_path(tokens)!r} does not exist at {format_path(tokens[: depth + 1])!r}: {exc}") from None
    return node


def exists(spec: Any, path: str | tuple[Token, ...]) -> bool:
    try:
        resolve(spec, path)
    except PathError:
        return False
    return True


def _check_replaceable(tokens: tuple[Token, ...], depth: int, child: Any, want: type) -> None:
    """A missing (or null) step may be created; a value of the wrong kind is never silently replaced."""
    if child is None or isinstance(child, want):
        return
    raise PathError(
        f"path {format_path(tokens)!r} cannot be set: {format_path(tokens[: depth + 1])!r} is a {_kind(child)} "
        f"({child!r}) in the partial spec, not a {'list' if want is list else 'mapping'}"
    )


def set_path(partial: dict, path: str | tuple[Token, ...], value: Any, reference: Callable[[], Any] | Any = None) -> None:
    """Set ``path`` in the partial spec ``partial`` in place.

    A partial spec leaves defaults out, so a dict on the way may be missing and is then
    created. A *list* on the way that is missing (or null) is copied from ``reference`` (the
    tool's completion of the partial spec; a value or a zero-argument function returning
    it), because list positions only mean something against the complete list. A position or
    selector that does not exist in an existing partial list is an error, and so is a step that
    exists but is a value of the wrong kind (an integer where the path goes on into a mapping):
    it is never replaced silently.
    """
    tokens = parse_path(path) if isinstance(path, str) else path
    node: Any = partial
    ref: Any = None
    ref_loaded = False

    def ref_at(upto: int) -> Any:
        nonlocal ref, ref_loaded
        if not ref_loaded:
            ref = reference() if callable(reference) else reference
            ref_loaded = True
        return resolve(ref, tokens[:upto]) if upto else ref

    for depth, token in enumerate(tokens):
        last = depth == len(tokens) - 1
        if isinstance(token, Key):
            if not isinstance(node, dict):
                raise PathError(f"path {format_path(tokens)!r}: cannot take key {token.name!r} of a {_kind(node)}")
            if last:
                node[token.name] = value
                return
            child = node.get(token.name)
            want_list = not isinstance(tokens[depth + 1], Key)
            _check_replaceable(tokens, depth, child, list if want_list else dict)
            if want_list and not isinstance(child, list):
                try:
                    child = copy.deepcopy(ref_at(depth + 1))
                except (PathError, TypeError):
                    raise PathError(f"path {format_path(tokens)!r}: {format_path(tokens[: depth + 1])!r} is not a list in the complete spec") from None
                node[token.name] = child
            elif not want_list and not isinstance(child, dict):
                child = {}
                node[token.name] = child
            node = child
            continue
        try:
            child, position = _step(node, token)
        except PathError as exc:
            raise PathError(f"path {format_path(tokens)!r} cannot be set in the partial spec at {format_path(tokens[: depth + 1])!r}: {exc}") from None
        if last:
            node[position] = value
            return
        want_list = not isinstance(tokens[depth + 1], Key)
        _check_replaceable(tokens, depth, child, list if want_list else dict)
        if want_list and not isinstance(child, list):
            child = copy.deepcopy(ref_at(depth + 1))
            node[position] = child
        elif not want_list and not isinstance(child, dict):
            child = {}
            node[position] = child
        node = child
