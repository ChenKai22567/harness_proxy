import os

import customtkinter as ctk

from core.config_manager import get_resource_path
from gui.native_window import OpaqueWindow, disable_native_transitions
from gui.icons import glyph
from gui.theme import (
    COLOR_BG,
    COLOR_CARD_BORDER,
    COLOR_TEXT_HEADING,
    COLOR_TEXT_PRIMARY,
    FONT_FAMILY,
    SECTION_GAP,
    WINDOW_PADDING,
)
from gui.widgets import ActionButton


def page_header(parent, title, icon):
    band = ctk.CTkFrame(parent, fg_color=COLOR_BG, corner_radius=0)
    band.pack(fill="x")
    inner = ctk.CTkFrame(band, fg_color="transparent")
    inner.pack(fill="x", padx=WINDOW_PADDING, pady=(6, 12))
    ctk.CTkLabel(inner, text="", image=glyph(icon, 32), width=32, height=32).pack(side="left")
    ctk.CTkLabel(inner, text=title, anchor="w", text_color=COLOR_TEXT_HEADING,
                 font=ctk.CTkFont(family=FONT_FAMILY, size=20, weight="bold")).pack(side="left", padx=(10, 0))
    ctk.CTkFrame(band, height=1, corner_radius=0, fg_color=COLOR_CARD_BORDER).pack(fill="x", padx=WINDOW_PADDING)
    return inner


class DialogSurface(OpaqueWindow, ctk.CTkToplevel):
    """Lay out the whole dialog before its first native paint."""

    def __init__(self, parent):
        super().__init__(parent)
        self.withdraw()
        self.title("")
        self._parent = parent
        self.transient(parent)
        self.configure(fg_color=COLOR_BG)
        try:
            self.iconbitmap(get_resource_path("assets", "icon.ico"))
        except Exception:
            pass
        self.bind("<Map>", self._on_map, add="+")

    def _on_map(self, event):
        if event.widget is self and os.name == "nt":
            disable_native_transitions(self.winfo_id())

    def center_over_parent(self, width: int, height: int):
        height = min(height, int(self._reverse_window_scaling(self.winfo_screenheight() - 84)))
        physical_width = round(self._apply_window_scaling(width))
        physical_height = round(self._apply_window_scaling(height))
        x = self._parent.winfo_x() + (self._parent.winfo_width() - physical_width) // 2
        y = self._parent.winfo_y() - 24
        x = max(0, min(x, self.winfo_screenwidth() - physical_width))
        y = max(0, min(y, self.winfo_screenheight() - physical_height - 48))
        self.geometry(f"{width}x{height}+{x}+{y}")

    def present(self):
        if self.state() != "normal":
            self.update_idletasks()
            if os.name == "nt":
                disable_native_transitions(self.winfo_id())
            self.deiconify()
        self.lift()
        self.focus_force()


def replace_content(previous, prepared):
    """Place a fully laid-out frame in the viewport in one Tk update."""
    prepared.update_idletasks()
    if previous is not None:
        previous.pack_forget()
    prepared.pack(fill="x")
    if previous is not None:
        previous.destroy()


class Prompt(DialogSurface):
    def __init__(self, parent, title: str, message: str, confirm: bool, confirm_text="继续"):
        super().__init__(parent)
        self.confirmed = False
        self.iconname(title)
        self.resizable(False, False)
        page_header(self, title, "notice")
        ctk.CTkLabel(
            self, text=message, height=20, anchor="w", justify="left", wraplength=420,
            text_color=COLOR_TEXT_PRIMARY, font=ctk.CTkFont(family=FONT_FAMILY, size=13),
        ).pack(fill="x", padx=WINDOW_PADDING, pady=(14, 3))
        actions = ctk.CTkFrame(self, fg_color="transparent")
        actions.pack(fill="x", padx=WINDOW_PADDING, pady=(SECTION_GAP, 16))
        primary = ActionButton(
            actions, text=confirm_text if confirm else "确定", width=76, kind="primary",
            command=self._accept,
        )
        primary.pack(side="right")
        first_focus = primary
        if confirm:
            first_focus = ActionButton(actions, text="取消", width=76, command=self.destroy)
            first_focus.pack(side="right", padx=(0, 8))
        self.bind("<Escape>", lambda _event: self.destroy())
        self.update_idletasks()
        height = round(self._reverse_window_scaling(self.winfo_reqheight()))
        self.center_over_parent(466, max(140, height))
        self.present()
        if confirm:
            self.grab_set()
        first_focus._canvas.focus_set()

    def _accept(self):
        self.confirmed = True
        self.destroy()


def ask_confirmation(owner, title: str, message: str, confirm_text="继续") -> bool:
    prompt = Prompt(owner, title, message, confirm=True, confirm_text=confirm_text)
    prompt.wait_window()
    return prompt.confirmed


def show_message(owner, title: str, message: str):
    return Prompt(owner, title, message, confirm=False)
