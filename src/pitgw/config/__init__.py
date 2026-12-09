"""Local configuration parsing and inspection."""


class ConfigError(ValueError):
    """Invalid configuration. Diagnostics contain setting names and constraints."""
