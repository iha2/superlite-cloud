"""Shared error types for slcloud."""


class NotFound(Exception):
    """A requested workspace, task, lesson or key does not exist."""


class HandleTaken(ValueError):
    """A member handle is already used by another member (handles are unique across all workspaces)."""

    def __init__(self, handle: str = ""):
        super().__init__("handle taken")
        self.handle = handle


class BadTransition(Exception):
    """A task status change the engine does not allow."""


class Rejected(Exception):
    """A request was refused on its content."""


class Blocked(Rejected):
    """The baseline check found reasons a run cannot start; `.problems` lists all of them."""

    def __init__(self, problems: list):
        from .baseline import text  # baseline imports this module
        self.problems = list(problems)
        super().__init__(text(self.problems))


class BadRequest(Rejected):
    """A request with malformed input (HTTP 400)."""


class Conflict(BadTransition):
    """The action conflicts with the current state (HTTP 409)."""


class Forbidden(Exception):
    """The caller's role does not allow the action."""
