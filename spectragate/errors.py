class InputError(ValueError):
    """The request cannot be evaluated under the product input contract."""


class MissingArtifact(InputError):
    """The requested stored artifact could not be found."""


class GateBlocked(InputError):
    """The model qualification requirements were not met."""

    def __init__(self, report):
        super().__init__('试批未达到放行条件')
        self.report = report


class TrialIncomplete(InputError):
    """A registered station has not handed in all of its trial evidence."""

    def __init__(self, view=None):
        super().__init__('多工位试验数据未交齐，试验尚未完成')
        self.view = view
