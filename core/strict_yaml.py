"""Strict YAML for domain data files (priors, verification packs).

``yaml.safe_load`` silently keeps the *last* of two duplicate keys, so a typo in a data
file could change a prior or a tolerance without anyone noticing. This loader is a
``SafeLoader`` (no arbitrary objects) that refuses duplicate keys instead.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml


class StrictYamlError(ValueError):
    """Not valid YAML, or a mapping repeats a key."""


class _UniqueKeyLoader(yaml.SafeLoader):
    """SafeLoader that rejects duplicate mapping keys instead of keeping the last one."""


def _construct_mapping(loader: _UniqueKeyLoader, node: yaml.MappingNode) -> dict[Any, Any]:
    keys: set[Any] = set()
    for key_node, _ in node.value:
        key = loader.construct_object(key_node)
        if key in keys:
            raise StrictYamlError(f"duplicate key {key!r} (line {key_node.start_mark.line + 1})")
        keys.add(key)
    return loader.construct_mapping(node)


_UniqueKeyLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _construct_mapping)


def load_strict_yaml(text: str, *, where: str = "<string>") -> Any:
    """Parse ``text``; raise StrictYamlError on invalid YAML or a duplicate key."""
    try:
        return yaml.load(text, Loader=_UniqueKeyLoader)  # a SafeLoader subclass
    except StrictYamlError as exc:
        raise StrictYamlError(f"{where}: {exc}") from None
    except yaml.YAMLError as exc:
        raise StrictYamlError(f"{where}: not valid YAML: {exc}") from exc


def read_strict_yaml(path: str | Path) -> Any:
    return load_strict_yaml(Path(path).read_text(encoding="utf-8"), where=str(path))
