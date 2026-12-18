"""Read local semantic definitions with the safe libyaml parser when available."""
import yaml


def read_yaml(data):
    # Always reread the bytes for evidence checks. Never cache mutable source records.
    return yaml.load(data, Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader))
