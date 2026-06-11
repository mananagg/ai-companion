"""Loads config.yaml. Nothing in the engine code hardcodes a model or
threshold — it all comes from here."""
import os
import yaml


class Config:
    def __init__(self, data: dict):
        self._d = data

    @classmethod
    def load(cls, path: str = "config.yaml") -> "Config":
        with open(path, "r") as f:
            return cls(yaml.safe_load(f))

    def get(self, *keys, default=None):
        node = self._d
        for k in keys:
            if not isinstance(node, dict) or k not in node:
                return default
            node = node[k]
        return node

    def section(self, *keys) -> dict:
        return self.get(*keys, default={}) or {}

    def set(self, *keys, value):
        """Programmatic override (e.g. CLI flags). Creates nesting as needed."""
        node = self._d
        for k in keys[:-1]:
            node = node.setdefault(k, {})
        node[keys[-1]] = value


def expand(path: str) -> str:
    return os.path.expanduser(os.path.expandvars(path))
