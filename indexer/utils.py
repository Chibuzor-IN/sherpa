import fnmatch
import hashlib
import math
import os

from typing import Iterable


def is_ignored(relative_path: str, ignore_list: Iterable[str]) -> bool:
    """
    Whether a project-relative path is excluded by the project's ignore list.

    - A bare name ("node_modules", "tests") matches a file or directory with that name at
      any depth.
    - An entry containing "/" is a glob matched against the whole relative path, so it
      can target specific locations: "django/contrib/*/migrations" skips app migrations
      but keeps "django/db/migrations".

    A path is also ignored when any of its parent directories is.
    """
    parts = os.path.normpath(relative_path).replace(os.sep, "/").split("/")
    prefixes = ["/".join(parts[: i + 1]) for i in range(len(parts))]
    for entry in ignore_list:
        entry = entry.strip("/")
        if "/" in entry:
            if any(fnmatch.fnmatchcase(prefix, entry) for prefix in prefixes):
                return True
        elif entry in parts:
            return True
    return False


def compute_resolution_param(n: int) -> float:
    """
    Returns a 'resolution parameter' for a community-detection algorithm
    based on the number of nodes n.

    - For n <= 1, returns ~0.50
    - For 1 < n < 50, uses a smooth sigmoid that transitions from ~0.50 to ~1.00
    - For n >= 50, returns 1.00
    """

    # If n >= 50, fix resolution = 1.0
    if n >= 50:
        return 1.0

    # If n <= 1, just return ~0.50
    if n <= 1:
        return 0.50

    # Otherwise, smoothly interpolate between 0.50 at n=1 and ~1.0 at n=50
    # We'll map n from [1..50] onto a standard logistic domain of about [-6..+6].
    #   x = -6 at n=1 and x = +6 at n=50.
    # Then logistic(x) goes from ~0.0025 to ~0.9975, so we offset + scale it:
    #   final = 0.50 + 0.50 * logistic(x)
    #
    # This yields ~0.50 at n=1 and ~0.99+ by n=50 (close to 1.0).
    x = (n - 1) / 49.0 * 12.0 - 6.0  # Maps n=1..50 to x=-6..+6
    sigmoid = 1.0 / (1.0 + math.exp(-x))  # Standard logistic from ~0 to ~1
    # Scale/offset so that it goes from ~0.50 to ~1
    return 0.50 + 0.50 * sigmoid


async def asyncify_iter(iter):
    """
    Decorator to turn a synchronous iter into an asynchronous one.
    """
    for item in iter:
        yield item


def semaphored_routine(semaphore, func):
    async def wrapper(*args, **kwargs):
        async with semaphore:
            return await func(*args, **kwargs)

    return wrapper


def hexify_string(input_string: str) -> str:
    return hashlib.sha256(input_string.encode()).hexdigest()
