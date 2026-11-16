"""Shared test doubles and fixture helpers for libvirt containment tests."""



class FakeLibvirtError(Exception):
    """Provide the error-code interface used by libvirt error classification."""

    def __init__(self, message="libvirt failure", code=1):
        super().__init__(message)
        self.code = code

    def get_error_code(self):
        """Return the simulated libvirt error code."""
        return self.code

