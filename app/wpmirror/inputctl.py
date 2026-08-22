"""Device-control seam (STRETCH — deliberately not implemented today).

The Lumia 1020 is interop-unlocked, which may enable privileged input-injection
routes (e.g. WP8.1 interop services, MTP+vendor APIs, or a deployed phone-side
agent). Nothing in the 2014 reference implements input, so v0 only defines the
interface the rest of the app will call once a route exists.
"""
from __future__ import annotations

from abc import ABC, abstractmethod


class InputController(ABC):
    """Mirror-side input injection. Coordinates are in FRAME pixel space
    (portrait-upright, same space screenshots are saved in)."""

    @abstractmethod
    def tap(self, x: int, y: int) -> None: ...

    @abstractmethod
    def swipe(self, x0: int, y0: int, x1: int, y1: int, ms: int = 200) -> None: ...

    @abstractmethod
    def key(self, name: str) -> None:  # "back" | "search" | "home"
        ...

    @abstractmethod
    def text(self, s: str) -> None: ...


class NotImplementedController(InputController):
    """Default seam stub: fails loudly with a pointer to what's needed."""

    def _fail(self):
        raise NotImplementedError(
            "Input injection not implemented. Candidate routes for the interop-"
            "unlocked Lumia 1020: (1) WP8.1 interop-level injection services, "
            "(2) phone-side agent app receiving commands over USB/MTP, "
            "(3) vendor debug interfaces. See app/NOTES.md D4.")

    def tap(self, x, y): self._fail()
    def swipe(self, x0, y0, x1, y1, ms=200): self._fail()
    def key(self, name): self._fail()
    def text(self, s): self._fail()
