"""System proxy controls shared by the proxy card and notification menu."""
import time
import customtkinter as ctk

from core.proxy_profiles import ProxyError
from core.system_proxy import ConfirmTakeover, SystemProxy
from gui.dialog_base import Prompt, show_message
from gui.theme import (COLOR_ERROR_TEXT, COLOR_SUCCESS_TEXT, COLOR_TEXT_MUTED, COLOR_TEXT_PRIMARY,
                       FONT_FAMILY)
from gui.widgets import ProxySwitch


def _rate(value):
    if value < 1024:
        return f"{value:.0f} B/s"
    if value < 1024 ** 2:
        return f"{value / 1024:.1f} KB/s"
    return f"{value / 1024 ** 2:.1f} MB/s"


class SystemProxyRow(ctk.CTkFrame):
    def __init__(self, parent, host):
        super().__init__(parent, fg_color="transparent")
        self.host = host
        self.backend = SystemProxy()
        self.active = self.busy = self.polling = False
        self.generation = 0
        self.note = "已关闭"
        self.error = False
        self.prompt = None
        self._last_sample = None
        self.grid_columnconfigure(1, weight=1)
        ctk.CTkLabel(self, text="全局代理", text_color=COLOR_TEXT_PRIMARY,
                     font=ctk.CTkFont(family=FONT_FAMILY, size=13, weight="bold")
                     ).grid(row=0, column=0, sticky="w")
        self.status = ctk.CTkLabel(self, text=self.note, anchor="w", text_color=COLOR_TEXT_MUTED,
                                   font=ctk.CTkFont(family=FONT_FAMILY, size=12))
        self.status.grid(row=0, column=1, sticky="w", padx=12)
        self.upload = self._rate_label("上传", 2)
        self.download = self._rate_label("下载", 3)
        self.switch = ProxySwitch(self, self.toggle)
        self.switch.grid(row=0, column=4, sticky="e")

    def _rate_label(self, name, column):
        label = ctk.CTkLabel(self, text=f"{name}  —", width=96, anchor="w",
                             text_color=COLOR_TEXT_MUTED, font=ctk.CTkFont(family=FONT_FAMILY, size=11))
        label.grid(row=0, column=column, padx=(0, 4))
        return label

    def _sample_traffic(self):
        listener = self.backend.listener if self.active else None
        sample = None
        rates = ("—", "—")
        if listener:
            sample = (listener, time.monotonic(), listener.uploaded, listener.downloaded)
            old = self._last_sample
            if old and old[0] is listener and sample[1] > old[1]:
                rates = tuple(_rate((sample[i] - old[i]) / (sample[1] - old[1])) for i in (2, 3))
        self._last_sample = sample
        for widget, direction, rate in zip((self.upload, self.download), ("上传", "下载"), rates):
            text = f"{direction}  {rate}"
            if widget.cget("text") != text:
                widget.configure(text=text)

    def render(self):
        self.switch.display(self.active, self.busy)
        text = self.note
        if self.active and not self.busy and not self.error:
            if self.host.engine.builtin:
                name = self.host.engine.embedded.view()["choices"].get("shared", "")
                text = "已开启 · " + (name[:12] + "…" if len(name) > 13 else name or "共用节点")
            else:
                text = "已开启 · 外部代理"
        color = COLOR_ERROR_TEXT if self.error else COLOR_SUCCESS_TEXT if self.active else COLOR_TEXT_MUTED
        self.status.configure(text=text, text_color=color)
        tray = getattr(self.host, "tray", None)
        state = (self.active, self.busy)
        if tray and tray.icon and getattr(self, "_tray_state", None) != state:
            tray.icon.update_menu()
            self._tray_state = state

    def poll(self, *, check_legacy=False):
        if not self.host.is_running:
            return
        self.after(1000, self.poll)
        self._sample_traffic()
        if self.busy or self.polling or not (check_legacy or self.active or self.backend.path.exists()):
            return
        generation = self.generation
        self.polling = True

        def check():
            try:
                result = self.backend.status(check_legacy=check_legacy)
            except Exception:
                result = None
            self.host._dispatch_ui(lambda: finish(result))

        def finish(result):
            self.polling = False
            if generation != self.generation:
                return
            if result is None:
                self.error, self.note = True, "读取或恢复失败，请重试"
            elif self.active != result:
                self.active, self.error, self.note = result, False, "已结束接管"
            self.render()
        self.host._executor.submit(check)

    def _run(self, work, pending, success, failure=None):
        if self.busy:
            return
        self.busy, self.error, self.note = True, False, pending
        self.generation += 1
        self.host._proxy_tasks += 1
        self.render()

        def finish(result, error):
            self.host._proxy_tasks -= 1
            self.busy = False
            if error:
                if isinstance(error, ConfirmTakeover):
                    self._confirm(error.current)
                    return
                else:
                    if isinstance(error, (ProxyError, ValueError)):
                        msg = str(error)
                    elif isinstance(error, PermissionError):
                        msg = "Windows 策略或权限限制了系统代理设置。"
                    else:
                        msg = "操作失败，请检查系统设置和目录权限后重试。"
                    self.note, self.error = msg, True
                    if failure:
                        failure(msg)
                    elif not self.host.is_window_visible:
                        self.host._restore_from_tray()
                        self.after(50, lambda: show_message(self.host, "全局代理", msg))
            else:
                success(result)
            if self.host.is_running:
                self.render()

        def worker():
            try:
                result = work()
            except Exception as exc:
                self.host._dispatch_ui(lambda err=exc: finish(None, err))
            else:
                self.host._dispatch_ui(lambda: finish(result, None))
        self.host._executor.submit(worker)

    def _confirm(self, current):
        self.busy, self.note = True, "等待确认…"
        self.host._proxy_tasks += 1
        self.render()
        def ask():
            accepted = False
            try:
                if not self.host._exit_pending:
                    self.prompt = Prompt(self.host, "临时接管系统代理",
                                         "Windows 正在使用代理或自动配置脚本。关闭全局代理后，将恢复当前设置。",
                                         confirm=True, confirm_text="临时接管")
                    self.prompt.wait_window()
                    accepted = self.prompt.confirmed
            finally:
                self.prompt = None
                self.busy = False
                self.host._proxy_tasks -= 1
            if accepted and not self.host._exit_pending:
                self.enable(current)
            else:
                self.note = "已取消接管"
                self.render()
        if not self.host.is_window_visible and not self.host._exit_pending:
            self.host._restore_from_tray()
        self.after(50, ask)

    def toggle(self):
        if self.busy or self.host._exit_pending:
            return
        if self.active or (self.error and self.backend.path.exists()):
            self.release()
        elif self.host.engine.builtin and not self.host.engine.embedded.view()["configured"]:
            if not self.host.is_window_visible:
                self.host._restore_from_tray()
            def open_import():
                if not self.host._exit_pending:
                    self.host._open_proxy_config()
                    self.host._profile_dialog.enable_after_import = True
            self.after(40, open_import)
        else:
            self.enable()

    def enable(self, confirmed=None):
        cfg = self.host.config_mgr.snapshot()["proxy"]
        def done(_):
            self.active = True
            self._sample_traffic()
        self._run(lambda: self.backend.apply(self.host.engine, cfg, confirmed=confirmed),
                  "正在开启…", done)

    def release(self, after=None, failure=None, *, exiting=False):
        def done(message):
            self.active, self.note = False, message
            self._sample_traffic()
            if after:
                after()
        self._run(lambda: self.backend.disable(exiting=exiting), "正在恢复…", done, failure)

    def save_config(self, candidate, done, failure):
        if self.busy or self.host._exit_pending:
            failure("系统代理正在切换，请稍后重试。")
            return
        config = self.host.config_mgr
        before = config.snapshot()
        def commit():
            config.save_candidate(before, candidate)
        if before["proxy"] == candidate["proxy"] or not (self.active or self.backend.path.exists()):
            try:
                commit()
            except (ValueError, OSError):
                failure("无法保存配置，请重新打开设置后重试。")
            else:
                done()
            return
        def apply():
            if self.backend.status():
                self.backend.apply(self.host.engine, candidate["proxy"], commit=commit)
            else:
                commit()
        self._run(apply, "正在切换…", lambda _: done(), failure)
