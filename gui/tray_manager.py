import os
import threading
from typing import Callable, Optional
from PIL import Image, ImageDraw
import pystray

from gui.theme import COLOR_ACCENT
from gui.shell_icons import icon_size, load_icon, user32


class _TrayIcon(pystray.Icon):
    """Supply pystray with an HICON sized for Explorer's notification area."""

    def __init__(self, *args, ico_path, **kwargs):
        self._ico_path = ico_path
        self._frame_size = None
        super().__init__(*args, **kwargs)

    def _assert_icon_handle(self):
        size = icon_size(user32.FindWindowW("Shell_TrayWnd", None), small=True)
        if self._icon_handle and self._frame_size == size:
            return
        handle = load_icon(self._ico_path, size)
        if handle:
            self._release_icon()
            self._icon_handle = handle
            self._frame_size = size
        else:
            super()._assert_icon_handle()

class TrayManager:
    def __init__(
        self,
        app_icon_path: str,
        on_show_window: Callable[[], None],
        on_exit_app: Callable[[], None],
        on_launch_antigravity: Optional[Callable[[], None]] = None,
        on_launch_codex: Optional[Callable[[], None]] = None,
        on_launch_all: Optional[Callable[[], None]] = None,
        on_stop_all: Optional[Callable[[], None]] = None,
        on_system_proxy=None,
        system_proxy_state=None,
    ):
        self.app_icon_path = app_icon_path
        self.on_show_window = on_show_window
        self.on_exit_app = on_exit_app
        self.on_launch_antigravity = on_launch_antigravity
        self.on_launch_codex = on_launch_codex
        self.on_launch_all = on_launch_all
        self.on_stop_all = on_stop_all
        self.on_system_proxy = on_system_proxy
        self.system_proxy_state = system_proxy_state
        self.icon: Optional[pystray.Icon] = None
        self._thread: Optional[threading.Thread] = None

    def _create_image(self):
        # Prefer the dedicated small-size artwork, preserving its alpha channel.
        tray_path = os.path.join(os.path.dirname(self.app_icon_path), "tray_icon.png")
        for candidate in (tray_path, self.app_icon_path):
            if not os.path.exists(candidate):
                continue
            try:
                with Image.open(candidate) as source:
                    image = source.convert("RGBA")
                    if image.width != image.height:
                        side = max(image.size)
                        square = Image.new("RGBA", (side, side), (0, 0, 0, 0))
                        square.alpha_composite(
                            image,
                            ((side - image.width) // 2, (side - image.height) // 2),
                        )
                        image = square
                    return image.copy()
            except Exception:
                continue

        # Keep the fallback identifiable as the application instead of showing
        # an opaque blue block when packaging/resource discovery regresses.
        image = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
        draw = ImageDraw.Draw(image)
        draw.rounded_rectangle((3, 3, 60, 60), radius=14, fill=COLOR_ACCENT)
        draw.line((20, 18, 20, 46), width=5, fill="white")
        draw.line((44, 18, 44, 46), width=5, fill="white")
        draw.line([(20, 30), (29, 30), (35, 34), (44, 34)], width=5, fill="white")
        for x, y in ((20, 18), (20, 46), (44, 18), (44, 46)):
            draw.ellipse((x - 4, y - 4, x + 4, y + 4), fill="white")
        return image

    def _build_menu(self):
        menu_items = []
        if self.on_launch_antigravity:
            menu_items.append(pystray.MenuItem("启动 Antigravity", lambda: self.on_launch_antigravity()))
        if self.on_launch_codex:
            menu_items.append(pystray.MenuItem("启动 Codex", lambda: self.on_launch_codex()))
        if self.on_launch_all:
            menu_items.append(pystray.MenuItem("一键全部启动", lambda: self.on_launch_all()))
        if self.on_stop_all:
            menu_items.append(pystray.MenuItem("结束所有进程", lambda: self.on_stop_all()))

        menu_items.append(pystray.Menu.SEPARATOR)
        if self.on_system_proxy:
            menu_items.append(pystray.MenuItem(
                "全局代理", lambda: self.on_system_proxy(),
                checked=lambda _: self.system_proxy_state()[0],
                enabled=lambda _: not self.system_proxy_state()[1],
            ))
        menu_items.append(pystray.MenuItem("显示主窗口", lambda: self.on_show_window(), default=True))
        menu_items.append(pystray.MenuItem("退出程序", lambda: self.on_exit_app()))

        return pystray.Menu(*menu_items)

    def start(self):
        if self.icon is not None:
            return

        def _run():
            image = self._create_image()
            self.icon = _TrayIcon(
                "HarnessProxyLauncher",
                image,
                "Harness代理启动",
                menu=self._build_menu(),
                ico_path=os.path.join(os.path.dirname(self.app_icon_path), "icon.ico"),
            )
            self.icon.run()

        self._thread = threading.Thread(target=_run, daemon=True)
        self._thread.start()

    def stop(self):
        if self.icon:
            try:
                self.icon.stop()
            except Exception:
                pass
            self.icon = None
