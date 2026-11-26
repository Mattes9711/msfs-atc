"""The overlay: a small window over the sim with what matters right now (2026-11-18).

COM and the next frequency, cleared altitude, squawk, QNH and runway, the last call from ATC, what to say next, and
the words while push-to-talk is held (the user's sketch of 2026-11-26). Compact, only the frequency and what to say. Frameless and always on top; it shows only during a flight, and only over MSFS
in windowed or borderless mode (exclusive fullscreen and VR draw over every window).

Its position, whether it is wanted and whether compact are remembered in overlay.json, next to window.json.
"""
import json
from pathlib import Path

from atc.app import window_state

SIZE = (340, 256)  # two lines of the last call and three to say
COMPACT_SIZE = (340, 136)  # the frequency row and three lines to say
MARGIN = 24  # from the screen's right edge, first start
TOP = 96  # from the screen's top, first start: below the sim's own toolbar


class Overlay:
    """The pywebview window behind App.overlay: wanted (the user's choice), show() and hide()."""

    def __init__(self, path: Path, x: int | None = None, y: int | None = None, wanted: bool = True,
                 compact: bool = False):
        self.path, self.x, self.y, self._wanted, self._compact = path, x, y, wanted, compact
        self.window = None

    @classmethod
    def load(cls, path: Path, screens) -> "Overlay":
        """The saved place if it is still on a screen, else the top right of the first screen."""
        x = y = None
        wanted, compact = True, False
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            wanted = bool(data.get("visible", True))
            compact = bool(data.get("compact", False))
            x, y = int(data["x"]), int(data["y"])
            if screens and not window_state.on_screen(window_state.Geometry(x, y, *SIZE), screens):
                x = y = None
        except (OSError, ValueError, KeyError, TypeError):
            pass
        if x is None and screens:
            s = screens[0]
            x, y = s.x + s.width - SIZE[0] - MARGIN, s.y + TOP
        return cls(path, x, y, wanted, compact)

    @property
    def wanted(self) -> bool:
        return self._wanted

    @wanted.setter
    def wanted(self, value: bool) -> None:
        self._wanted = value
        self.save()

    @property
    def compact(self) -> bool:
        return self._compact

    @compact.setter
    def compact(self, value: bool) -> None:
        self._compact = value
        if self.window is not None:
            self.window.resize(*self.size)  # the top left stays where it is
        self.save()

    @property
    def size(self) -> tuple[int, int]:
        return COMPACT_SIZE if self._compact else SIZE

    def attach(self, window) -> None:
        self.window = window
        window.events.moved += self._moved

    def _moved(self, x: int, y: int) -> None:
        self.x, self.y = x, y

    def show(self) -> None:
        if self.window is not None:
            self.window.show()
            # pywebview sizes the window with its frame and only then drops the frame: the page is the frame
            # smaller (324 x 193 instead of 340 x 232) and the say box is cut off. Sized again, it is the page.
            self.window.resize(*self.size)

    def hide(self) -> None:
        if self.window is not None:
            self.window.hide()

    def save(self) -> None:
        data = {"visible": self._wanted, "compact": self._compact}
        if self.x is not None and self.y is not None:
            data |= {"x": self.x, "y": self.y}
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(data), encoding="utf-8")
        except OSError:
            pass  # not remembered, the overlay still works
