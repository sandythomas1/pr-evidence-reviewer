"""The random boundary that marks where untrusted text starts and ends in a prompt.

Shared by claim extraction and claim assessment. The boundary is drawn afresh for each prompt and
drawn again if the text it wraps already holds it, so the PR author can't close a block early.
"""

from collections.abc import Callable

# A random boundary is never in the text in practice; this only stops a broken generator looping.
MAX_BOUNDARY_DRAWS = 32


def fresh_boundary(new_boundary: Callable[[], str], *texts: str) -> str:
    """A boundary from `new_boundary` that appears in none of `texts`, drawn again if it does."""
    for _ in range(MAX_BOUNDARY_DRAWS):
        boundary = new_boundary()
        if boundary and not any(boundary in text for text in texts):
            return boundary
    raise RuntimeError("couldn't draw a boundary that isn't in the evidence")
