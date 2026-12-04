"""Cut a release (`python -m release cut X.Y.Z`) and verify a pushed release tag (`python -m release verify-tag vX.Y.Z`)."""


class ReleaseError(Exception):
    """A release check failed; the message says which and what was found."""
