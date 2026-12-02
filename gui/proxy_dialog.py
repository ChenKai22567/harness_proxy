"""Compact node chooser and profile imports, with background I/O on the host executor."""
import time
from tkinter import filedialog, ttk
import customtkinter as ctk
from customtkinter.windows.widgets.scaling.scaling_tracker import ScalingTracker

from core.embedded_proxy import MissingChoice
from core.proxy_profiles import ProxyError, clash_profiles
from gui.dialog_base import DialogSurface, page_header
from gui.theme import *  # shared Windows surface and typography tokens
from gui.widgets import ActionButton, PolishedComboBox


class ProxyDialog(DialogSurface):
    def __init__(self, host, title):
        super().__init__(host)
        self.host = host
        self.backend = host.engine.embedded
        self.busy = False
        self.iconname(title)
        self.bind("<Escape>", lambda _e: self.close())
        self.protocol("WM_DELETE_WINDOW", self.close)

    def close(self):
        if not self.busy:
            self.destroy()

    def run(self, work, done):
        if self.busy:
            return
        self.busy = True
        self.host._proxy_tasks += 1
        self.status.configure(text="处理中…", text_color=COLOR_TEXT_MUTED)

        def finish(result, error):
            self.host._proxy_tasks -= 1
            self.busy = False
            if not self.winfo_exists():
                return
            if isinstance(error, MissingChoice):
                self.status.configure(text=str(error), text_color=COLOR_ERROR_TEXT)
                self.replace_missing(error.nodes)
            elif error:
                self.status.configure(text=str(error) if isinstance(error, ProxyError) else "操作失败，请检查配置或文件权限。",
                                      text_color=COLOR_ERROR_TEXT)
            else:
                done(result)

        def worker():
            try:
                result = work()
            except Exception as error:
                self.host._dispatch_ui(lambda err=error: finish(None, err))
            else:
                self.host._dispatch_ui(lambda: finish(result, None))
        self.host._executor.submit(worker)

    def status_line(self):
        self.status = ctk.CTkLabel(self, text="", anchor="w", justify="left", wraplength=450,
                                   text_color=COLOR_TEXT_MUTED)
        self.status.pack(fill="x", padx=WINDOW_PADDING, pady=(6, 10))


class NodePicker(ProxyDialog):
    def __init__(self, host, key, nodes=None, replacement=None):
        label = {"shared": "共用节点", "codex": "Codex 节点", "antigravity": "Antigravity 节点"}[key]
        super().__init__(host, label)
        self.key = key
        self.replacement = replacement
        view = self.backend.view()
        self.nodes = list(nodes if replacement else view["nodes"])
        self.current = None if replacement else view["choices"].get(key)
        self.shared = view["choices"].get("shared")
        self._poll_id = None
        self._revision = None
        self._shown = {}
        self._progress = self.backend.delays.snapshot()
        header = page_header(self, "重选共用节点" if replacement else label, "network")
        self.count = ctk.CTkLabel(header, text="", text_color=COLOR_TEXT_MUTED,
                                  font=ctk.CTkFont(family=FONT_FAMILY, size=12))
        self.count.pack(side="right")

        content = ctk.CTkFrame(self, fg_color="transparent")
        content.pack(fill="both", expand=True, padx=WINDOW_PADDING, pady=(12, 0))
        filters = ctk.CTkFrame(content, fg_color="transparent")
        filters.pack(fill="x", pady=(0, 9))
        ctk.CTkLabel(filters, text="搜索", text_color=COLOR_TEXT_MUTED,
                     font=ctk.CTkFont(family=FONT_FAMILY, size=13)).pack(side="left", padx=(0, 10))
        self.search = ctk.CTkEntry(filters, placeholder_text="节点名称", height=34, corner_radius=BUTTON_RADIUS,
                                   border_width=1, border_color=COLOR_BORDER_STRONG, fg_color=COLOR_CARD_BG,
                                   text_color=COLOR_TEXT_PRIMARY, placeholder_text_color=COLOR_TEXT_SUBTLE,
                                   font=ctk.CTkFont(family=FONT_FAMILY, size=13))
        self.search.pack(side="left", fill="x", expand=True)
        self.search.bind("<KeyRelease>", self._filter)
        for event in ("<<Cut>>", "<<Paste>>"):
            self.search.bind(event, lambda _: self.after_idle(self._filter), add="+")
        self.search.bind("<Down>", self._focus_table)
        body = ctk.CTkFrame(content, fg_color=COLOR_CARD_BG, corner_radius=CARD_RADIUS, border_width=1,
                            border_color=COLOR_CARD_BORDER)
        body.pack(fill="both", expand=True)
        self.table = ttk.Treeview(body, columns=("name", "time", "delay"), show="headings", selectmode="browse",
                                  style="Harness.Treeview", takefocus=True, height=5)
        self._style_table()
        scroll = ctk.CTkScrollbar(body, width=12, command=self.table.yview,
                                  button_color=COLOR_SCROLLBAR, button_hover_color=COLOR_SCROLLBAR_HOVER)
        scroll.pack(side="right", fill="y", padx=(0, 3), pady=5)
        self.table.configure(yscrollcommand=scroll.set)
        self.table.pack(fill="both", expand=True, padx=(6, 0), pady=5)
        self.table.bind("<Double-Button-1>", self._double_click)
        self.table.bind("<Return>", lambda _: self.apply())
        self.table.bind("<<TreeviewSelect>>", lambda _: self._buttons())
        self.empty = ctk.CTkLabel(body, text="没有匹配的节点", text_color=COLOR_TEXT_MUTED,
                                  fg_color=COLOR_CARD_BG)

        self.status_line()
        actions = ctk.CTkFrame(self, fg_color="transparent")
        actions.pack(side="bottom", before=content, fill="x", padx=WINDOW_PADDING, pady=(0, 14))
        self.status.pack_configure(side="bottom", before=content)
        if not replacement:
            self.batch = ActionButton(actions, text="测试全部节点", width=110, kind="accent", command=self.test_all)
            self.batch.pack(side="left")
            self.single = ActionButton(actions, text="测试所选", width=83, command=self.test_selected)
            self.single.pack(side="left", padx=(7, 0))
        self.apply_btn = ActionButton(actions, text="应用选择", width=92, kind="primary", command=self.apply)
        self.apply_btn.pack(side="right")
        self._query = ""
        self._make_ids()
        self._render()
        self.minsize(432, 325)
        self.center_over_parent(520, 480)
        self.present()
        self.table.focus_set()
        self.bind("<Control-f>", lambda _: self.search.focus_set())
        if not replacement:
            self._poll()

    def _style_table(self):
        scale = ScalingTracker.get_widget_scaling(self)
        def px(value):
            return max(1, round(value * scale))
        style = ttk.Style(self)
        style.layout("Harness.Treeview", [("Treeview.treearea", {"sticky": "nswe"})])
        style.configure("Harness.Treeview", background=COLOR_CARD_BG, fieldbackground=COLOR_CARD_BG,
                        foreground=COLOR_TEXT_PRIMARY, rowheight=px(32), borderwidth=0,
                        font=(FONT_FAMILY, -px(13)))
        style.map("Harness.Treeview", background=[("selected", COLOR_ACCENT_SOFT)],
                  foreground=[("selected", COLOR_ACCENT_HOVER)])
        style.layout("Harness.Treeview.Heading", [("Treeheading.padding", {"sticky": "nswe", "children":
                     [("Treeheading.text", {"sticky": "we"})]})])
        style.configure("Harness.Treeview.Heading", background=COLOR_CARD_SOFT, foreground=COLOR_TEXT_MUTED,
                        padding=(px(6), px(5)), font=(FONT_FAMILY, -px(12), "bold"))
        for column, caption, width, anchor in (("name", "节点名称", 240, "w"), ("time", "上次测速", 84, "center"),
                                                ("delay", "延迟", 82, "e")):
            self.table.heading(column, text=caption, anchor=anchor)
            self.table.column(column, width=px(width), minwidth=px(68 if column != "name" else 80),
                              stretch=column == "name", anchor=anchor)
        self.table.tag_configure("even", background=COLOR_CARD_BG)
        self.table.tag_configure("odd", background=COLOR_CARD_SOFT)
        self.table.tag_configure("current", foreground=COLOR_ACCENT)

    def _set_scaling(self, *args):
        super()._set_scaling(*args)
        if hasattr(self, "table"):
            self._style_table()

    def _make_ids(self):
        self._names = {f"n{i}": n for i, n in enumerate(self.nodes)}
        if self.key != "shared":
            self._names = {"follow": None, **self._names}

    def _row(self, name):
        label = name if name is not None else "跟随共用"
        if not self.replacement and self.current == name:
            label = "✓  " + label
        if self.replacement:
            return label, "—", "—"
        actual = self.shared if name is None else name
        p = self._progress
        record = p["records"].get(actual)
        stamp = "—"
        if record:
            measured = time.localtime(record[1])
            stamp = time.strftime("%H:%M" if measured[:3] == time.localtime()[:3] else "%m-%d %H:%M", measured)
        if actual in p["active"]:
            result = "测速中…"
        elif actual in p["waiting"]:
            result = "排队中"
        elif actual in p["unavailable"]:
            result = "失败"
        elif not record:
            result = "未测速"
        else:
            value = record[0]
            result = f"{value} ms" if isinstance(value, int) else ("超时" if value == "timeout" else "失败")
        return label, stamp, result

    def _render(self):
        selected = self.table.selection()
        previous = selected[0] if selected else ""
        self.table.delete(*self.table.get_children())
        self._shown.clear()
        first = preferred = None
        for iid, name in self._names.items():
            if self._query not in (name or "跟随共用").casefold():
                continue
            active = not self.replacement and name == self.current
            stripe = "odd" if len(self._shown) % 2 else "even"
            row = self._row(name)
            self.table.insert("", "end", iid=iid, values=row, tags=(stripe, "current") if active else (stripe,))
            self._shown[iid] = row
            first = first or iid
            if active:
                preferred = iid
        focus = previous if previous in self._shown else preferred or first
        if focus:
            self.table.selection_set(focus)
            self.table.focus(focus)
            self.table.see(focus)
            self.empty.place_forget()
        else:
            self.empty.place(relx=0.5, rely=0.5, anchor="center")
        shown = len(self._shown) - int("follow" in self._shown)
        self.count.configure(text=f"{shown} / {len(self.nodes)} 个节点" if self._query else f"{len(self.nodes)} 个节点")
        self._buttons()

    def _filter(self, _event=None):
        query = self.search.get().strip().casefold()
        if query != self._query:
            self._query = query
            self._render()

    def _focus_table(self, _event):
        self.table.focus_set()
        return "break"

    def _double_click(self, event):
        if self.table.identify_row(event.y) and self.table.identify_region(event.x, event.y) == "cell":
            self.apply()

    def _buttons(self):
        chosen = bool(self.table.selection())
        self.apply_btn.configure(state="normal" if chosen and not self.busy else "disabled")
        if not self.replacement:
            active = self._progress["busy"]
            self.single.configure(state="normal" if chosen and not active else "disabled")
            self.batch.configure(text="停止测速" if active else "测试全部节点")

    def _sync_progress(self):
        p = self.backend.delays.snapshot(self._revision)
        if p is None:
            return
        self._revision = p["revision"]
        self._progress = p
        view = self.backend.view()
        if self.nodes != view["nodes"] or self.current != view["choices"].get(self.key):
            self.nodes = view["nodes"]
            self.current = view["choices"].get(self.key)
            self.shared = view["choices"].get("shared")
            self._make_ids()
            self._render()
        else:
            self.shared = view["choices"].get("shared")
            for iid in self._shown:
                row = self._row(self._names[iid])
                if row != self._shown[iid]:
                    self.table.item(iid, values=row)
                    self._shown[iid] = row
        if not self.busy:
            total, done = p["total"], p["completed"]
            if p["message"]:
                text = f"{p['message']} · {done} / {total}"
            elif total:
                text = ("正在测速" if p["busy"] else "测速完成") + f" · {done} / {total}"
            else:
                text = "✓  当前使用的选项"
            self.status.configure(text=text, text_color=COLOR_TEXT_MUTED)
        self._buttons()

    def _poll(self):
        self._sync_progress()
        self._poll_id = self.after(150 if self._progress["busy"] else 450, self._poll)

    def destroy(self):
        if getattr(self, "_poll_id", None) is not None:
            self.after_cancel(self._poll_id)
            self._poll_id = None
        super().destroy()

    def test_all(self):
        if self.backend.delays.snapshot()["busy"]:
            self.backend.delays.cancel()
        else:
            self.backend.start_delays(self.host._executor)
        self._sync_progress()

    def test_selected(self):
        selection = self.table.selection()
        if selection:
            name = self._names[selection[0]] or self.shared
            if name is not None:
                self.backend.start_delays(self.host._executor, name)
                self._sync_progress()

    def apply(self):
        selection = self.table.selection()
        if not selection or self.busy:
            return
        value = self._names[selection[0]]
        if self.replacement:
            self.destroy()
            self.replacement(value)
        else:
            def done(_):
                self.host._update_preset_display()
                self.destroy()
            self.run(lambda: self.backend.select(self.key, value), done)


class ProfileDialog(ProxyDialog):
    def __init__(self, host):
        super().__init__(host, "代理配置")
        self.enable_after_import = False
        page_header(self, "代理配置", "network")
        self.profiles, active = clash_profiles()
        self.operation = None
        self.status = None
        local = self.section("从本机 Clash for Windows 导入")
        row = self.row(local)
        self.labels = [f"{i + 1}  {p.label}" for i, p in enumerate(self.profiles)]
        self.profile = PolishedComboBox(row, values=self.labels or ["未找到本机配置"], width=230)
        self.profile.pack(side="left", expand=True, fill="x")
        self.profile.set(self.labels[active] if self.labels else "未找到本机配置")
        btn = ActionButton(row, text="导入并切换", kind="accent", width=96, command=self.import_clash)
        btn.pack(side="right", padx=(8, 0))
        if not self.profiles:
            btn.configure(state="disabled")
        subscription = self.section("Clash / Mihomo 订阅与文件")
        row = self.row(subscription)
        self.url = ctk.CTkEntry(row, show="•", placeholder_text="粘贴 HTTPS 订阅链接",
                                corner_radius=BUTTON_RADIUS, height=32, border_width=1,
                                fg_color=COLOR_CARD_BG, border_color=COLOR_BORDER_STRONG,
                                text_color=COLOR_TEXT_PRIMARY, placeholder_text_color=COLOR_TEXT_MUTED)
        self.url.pack(side="left", expand=True, fill="x")
        ActionButton(row, text="导入订阅", width=96, command=self.import_url).pack(side="right", padx=(8, 0))
        row = self.row(subscription)
        ActionButton(row, text="导入本地 YAML", width=115, command=self.import_file).pack(side="left")
        self.update_btn = ActionButton(row, text="更新当前订阅", width=110, command=lambda: self.start(self.backend.refresh))
        self.update_btn.pack(side="left", padx=8)
        self.status_line()
        row = self.row()
        self.mode_btn = ActionButton(row, text="", width=148, command=self.toggle)
        self.mode_btn.pack(side="left")
        ActionButton(row, text="完成", width=72, kind="primary", command=self.close).pack(side="right")
        self.sync()
        self.minsize(432, 394)
        self.center_over_parent(492, 408)
        self.present()

    def section(self, title):
        card = ctk.CTkFrame(self, fg_color=COLOR_CARD_BG, corner_radius=CARD_RADIUS,
                            border_width=1, border_color=COLOR_CARD_BORDER)
        card.pack(fill="x", padx=WINDOW_PADDING, pady=(10, 0))
        ctk.CTkLabel(card, text=title, anchor="w", text_color=COLOR_TEXT_HEADING,
                     font=ctk.CTkFont(family=FONT_FAMILY, size=14, weight="bold")
                     ).pack(fill="x", padx=CARD_PADDING, pady=(10, 4))
        return card

    def row(self, parent=None):
        frame = ctk.CTkFrame(parent or self, fg_color="transparent")
        frame.pack(fill="x", padx=CARD_PADDING if parent is not None else WINDOW_PADDING, pady=(2, 12))
        return frame

    def sync(self):
        view = self.backend.view()
        self.update_btn.configure(state="normal" if view["can_update"] else "disabled")
        self.mode_btn.configure(text="使用外部代理" if self.host.engine.builtin else "使用已导入的内置代理",
                                state="normal" if self.host.engine.builtin or view["configured"] else "disabled")
        mode = "内置代理" if self.host.engine.builtin else "外部代理"
        self.status.configure(text=f"当前使用{mode} · 已导入 {len(view['nodes'])} 个节点", text_color=COLOR_TEXT_MUTED)

    def toggle(self):
        if not self.busy:
            if self.host.engine.builtin:
                self.switch("external")
            else:
                self.run(self.backend.ensure, lambda _: self.switch("builtin"))

    def switch(self, mode):
        candidate = self.host.config_mgr.snapshot()
        candidate["proxy"]["mode"] = mode
        self.busy = True
        def done():
            self.busy = False
            self.sync()
            self.host._update_preset_display()
            self.host._request_lightweight_refresh()
            if self.enable_after_import and mode == "builtin":
                self.enable_after_import = False
                self.close()
                self.host.global_proxy.enable()
        def failed(message):
            self.busy = False
            self.status.configure(text=message, text_color=COLOR_ERROR_TEXT)
        self.host.global_proxy.save_config(candidate, done, failed)

    def start(self, operation, **initial):
        if self.busy:
            return
        self.operation = (operation, initial)
        self.run(lambda: operation(**initial), lambda _: self.switch("builtin"))

    def replace_missing(self, nodes):
        operation, options = self.operation
        def replace(name):
            self.start(operation, **{**options, "reset_missing": True, "preferred": (name,)})
        NodePicker(self.host, "shared", nodes=nodes, replacement=replace)

    def import_file(self):
        if self.busy:
            return
        path = filedialog.askopenfilename(parent=self, title="选择 Clash 配置", filetypes=[("Clash YAML", "*.yaml *.yml")])
        if path:
            self.start(self.backend.install, file=path)

    def import_url(self):
        self.start(self.backend.install, url=self.url.get().strip())

    def import_clash(self):
        selected = self.profiles[self.labels.index(self.profile.get())]
        self.start(self.backend.install, file=selected.path, url=selected.url, preferred=selected.preferred,
                   clash_root=selected.path.parent.parent)
