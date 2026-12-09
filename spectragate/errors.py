class InputError(ValueError):
    """The request cannot be evaluated under the product input contract."""


class MissingArtifact(InputError):
    """The requested stored artifact could not be found."""


class GateBlocked(InputError):
    """The model qualification requirements were not met."""

    def __init__(self, report):
        super().__init__('试批未达到放行条件')
        self.report = report


class CaseConflict(InputError):
    """A partial-spectrum submission violates the one-spectrum-per-specimen rule."""
