"""pygame live-view window for a FrameSource stream."""
from __future__ import annotations

import time


class PygameViewer:
    """Open a window, blit frames scaled to fit. close() on ESC/window close.
    Runs the pump loop itself (viewer is the clock owner) via run()."""

    def __init__(self, caption="wp-mirror", max_w=420, max_h=760):
        self.caption = caption
        self.max_w = max_w
        self.max_h = max_h
        self._screen = None
        self._clock = None
        self.want_close = False
        self._last_fps_print = 0.0
        self._frames_since = 0

    def open(self, first_frame) -> None:
        import pygame
        pygame.init()
        w, h = first_frame.width, first_frame.height
        scale = min(self.max_w / w, self.max_h / h, 1.0)
        self.win_w, self.win_h = int(w * scale), int(h * scale)
        self._screen = pygame.display.set_mode((self.win_w, self.win_h))
        pygame.display.set_caption(self.caption)
        self._clock = pygame.time.Clock()

    def blit(self, frame) -> None:
        import pygame
        surf = pygame.image.frombuffer(frame.rgb, (frame.width, frame.height), "RGB")
        if (frame.width, frame.height) != (self.win_w, self.win_h):
            surf = pygame.transform.smoothscale(surf, (self.win_w, self.win_h))
        self._screen.blit(surf, (0, 0))
        pygame.display.flip()
        self._frames_since += 1
        now = time.time()
        if now - self._last_fps_print >= 2.0:
            fps = self._frames_since / (now - self._last_fps_print)
            pygame.display.set_caption(f"{self.caption} — {fps:.1f} fps")
            self._last_fps_print, self._frames_since = now, 0

    def pump(self) -> bool:
        """Handle events; return False when the user closed the window."""
        import pygame
        for ev in pygame.event.get():
            if ev.type == pygame.QUIT or (
                    ev.type == pygame.KEYDOWN and ev.key == pygame.K_ESCAPE):
                self.want_close = True
                return False
        self._clock.tick(60)
        return True

    def close(self) -> None:
        import pygame
        try:
            pygame.display.quit()
            pygame.quit()
        except Exception:
            pass
