"""Local persistence errors and file identity."""

type Identity = tuple[str, str]


class RegistryError(RuntimeError):
    """Sanitized failure of the local persistence boundary."""


class RegistryBusy(RegistryError):
    """Another database connection holds the write lock."""


class UnsafeStorage(RegistryError):
    """Adapter storage or the approved working directory cannot be verified."""


class UnusableTranscript(RegistryError):
    """An owned transcript cannot be used for exact restoration."""
