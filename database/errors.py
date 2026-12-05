"""Narrow persistence rejections shared with application adapters."""


class ConfigurationChangedError(ValueError):
    """A request refers to configuration which can no longer execute."""
