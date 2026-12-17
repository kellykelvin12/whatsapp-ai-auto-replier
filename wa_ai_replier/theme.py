"""Design tokens and ttk styling for the desktop GUI.

Everything here builds on ttk's ``clam`` theme. The native Windows themes
(``vista``/``xpnative``) draw most widgets with fixed system bitmaps and quietly
ignore ``background``/``foreground`` options, which is why colour settings used
to have no effect on buttons, tabs and entries. ``clam`` is fully colourable, so
one palette drives the whole window.
"""

from __future__ import annotations

import sys
import tkinter as tk
from dataclasses import dataclass, field
from tkinter import ttk


FONT_FAMILY = "Segoe UI" if sys.platform == "win32" else "Helvetica"
MONO_FAMILY = "Cascadia Mono" if sys.platform == "win32" else "Menlo"

# One spacing scale for the whole app; every pad value is a multiple of it.
SPACE_XS = 4
SPACE_SM = 8
SPACE_MD = 14
SPACE_LG = 20


@dataclass(frozen=True)
class Palette:
    name: str
    bg: str
    surface: str
    surface_alt: str
    border: str
    text: str
    text_muted: str
    text_faint: str
    accent: str
    accent_hover: str
    accent_text: str
    success: str
    warning: str
    danger: str
    field: str
    selection: str
    selection_text: str
    shadow: str
    # Checkbox box fill and outline. These need contrast against `surface`,
    # which rules out reusing `field` in the dark palette.
    indicator: str
    indicator_border: str


LIGHT = Palette(
    name="light",
    bg="#eef1f4",
    surface="#ffffff",
    surface_alt="#f6f8fa",
    border="#d6dce3",
    text="#12181f",
    text_muted="#5a6675",
    text_faint="#8a95a3",
    accent="#128c7e",          # WhatsApp teal
    accent_hover="#0e6f64",
    accent_text="#ffffff",
    success="#1f8a4c",
    warning="#b25e09",
    danger="#c0392b",
    field="#ffffff",
    selection="#128c7e",
    selection_text="#ffffff",
    shadow="#dbe1e8",
    indicator="#ffffff",
    indicator_border="#9aa4b0",
)

DARK = Palette(
    name="dark",
    bg="#14181d",
    surface="#1c2128",
    surface_alt="#232a32",
    border="#333c47",
    text="#e8edf3",
    text_muted="#9fadbd",
    text_faint="#71808f",
    accent="#25d366",          # WhatsApp green
    accent_hover="#1fb455",
    accent_text="#08120c",
    success="#3fce7a",
    warning="#e0a458",
    danger="#f2645a",
    field="#161b21",
    selection="#25d366",
    selection_text="#08120c",
    shadow="#0d1116",
    indicator="#3d4854",
    indicator_border="#6b7885",
)

PALETTES: dict[str, Palette] = {"light": LIGHT, "dark": DARK}


def detect_system_theme() -> str:
    """Return 'light' or 'dark' following the OS setting, defaulting to light."""
    if sys.platform == "win32":
        try:
            import winreg

            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
            ) as key:
                apps_use_light, _ = winreg.QueryValueEx(key, "AppsUseLightTheme")
                return "light" if apps_use_light else "dark"
        except OSError:
            return "light"
    return "light"


def resolve_theme(choice: str) -> Palette:
    if choice == "system":
        return PALETTES[detect_system_theme()]
    return PALETTES.get(choice, LIGHT)


@dataclass
class Fonts:
    base: tuple = field(default_factory=lambda: (FONT_FAMILY, 10))
    small: tuple = field(default_factory=lambda: (FONT_FAMILY, 9))
    tiny: tuple = field(default_factory=lambda: (FONT_FAMILY, 8))
    strong: tuple = field(default_factory=lambda: (FONT_FAMILY, 10, "bold"))
    heading: tuple = field(default_factory=lambda: (FONT_FAMILY, 12, "bold"))
    title: tuple = field(default_factory=lambda: (FONT_FAMILY, 15, "bold"))
    mono: tuple = field(default_factory=lambda: (MONO_FAMILY, 9))


FONTS = Fonts()


def apply_palette(root: tk.Misc, palette: Palette) -> None:
    """Restyle every ttk widget class in the app for the given palette."""
    style = ttk.Style(root)
    try:
        style.theme_use("clam")
    except tk.TclError:  # pragma: no cover - clam ships with every Tk build
        pass

    root.configure(background=palette.bg)

    # Classic tk widgets (Listbox, Text, Menu) read these defaults at creation.
    root.option_add("*Font", FONTS.base)
    root.option_add("*TCombobox*Listbox.background", palette.surface)
    root.option_add("*TCombobox*Listbox.foreground", palette.text)
    root.option_add("*TCombobox*Listbox.selectBackground", palette.selection)
    root.option_add("*TCombobox*Listbox.selectForeground", palette.selection_text)
    root.option_add("*TCombobox*Listbox.font", FONTS.base)

    style.configure(
        ".",
        background=palette.bg,
        foreground=palette.text,
        fieldbackground=palette.field,
        bordercolor=palette.border,
        darkcolor=palette.surface,
        lightcolor=palette.surface,
        troughcolor=palette.surface_alt,
        focuscolor=palette.accent,
        font=FONTS.base,
    )

    # --- Containers -----------------------------------------------------
    style.configure("TFrame", background=palette.bg)
    style.configure("Surface.TFrame", background=palette.surface)
    style.configure("Header.TFrame", background=palette.surface)
    style.configure("StatusBar.TFrame", background=palette.surface_alt)
    style.configure(
        "Card.TFrame",
        background=palette.surface,
        relief="solid",
        borderwidth=1,
        bordercolor=palette.border,
    )
    style.configure("CardBody.TFrame", background=palette.surface)
    style.configure("TSeparator", background=palette.border)

    # --- Labels ---------------------------------------------------------
    for name, fg, bg, fnt in (
        ("TLabel", palette.text, palette.bg, FONTS.base),
        ("Muted.TLabel", palette.text_muted, palette.bg, FONTS.small),
        ("Title.TLabel", palette.text, palette.surface, FONTS.title),
        ("Subtitle.TLabel", palette.text_muted, palette.surface, FONTS.small),
        ("Heading.TLabel", palette.text, palette.bg, FONTS.heading),
        ("CardTitle.TLabel", palette.text, palette.surface, FONTS.strong),
        ("CardHint.TLabel", palette.text_muted, palette.surface, FONTS.small),
        ("CardText.TLabel", palette.text, palette.surface, FONTS.base),
        ("FieldHint.TLabel", palette.text_faint, palette.surface, FONTS.tiny),
        ("StatusBar.TLabel", palette.text_muted, palette.surface_alt, FONTS.small),
        ("Accent.TLabel", palette.accent, palette.surface, FONTS.strong),
        ("Danger.TLabel", palette.danger, palette.surface, FONTS.small),
    ):
        style.configure(name, foreground=fg, background=bg, font=fnt)

    # Status pill: coloured text on a tinted chip.
    for name, colour in (
        ("PillIdle.TLabel", palette.text_muted),
        ("PillRunning.TLabel", palette.success),
        ("PillWarn.TLabel", palette.warning),
        ("PillError.TLabel", palette.danger),
    ):
        style.configure(
            name,
            foreground=colour,
            background=palette.surface_alt,
            font=FONTS.strong,
            padding=(10, 4),
        )

    # --- Buttons --------------------------------------------------------
    style.configure(
        "TButton",
        background=palette.surface_alt,
        foreground=palette.text,
        bordercolor=palette.border,
        lightcolor=palette.surface_alt,
        darkcolor=palette.surface_alt,
        relief="flat",
        borderwidth=1,
        focusthickness=1,
        padding=(12, 7),
        font=FONTS.base,
    )
    style.map(
        "TButton",
        background=[("disabled", palette.surface), ("pressed", palette.border), ("active", palette.border)],
        foreground=[("disabled", palette.text_faint)],
        bordercolor=[("active", palette.accent)],
    )

    style.configure(
        "Accent.TButton",
        background=palette.accent,
        foreground=palette.accent_text,
        bordercolor=palette.accent,
        lightcolor=palette.accent,
        darkcolor=palette.accent,
        relief="flat",
        borderwidth=1,
        padding=(14, 7),
        font=FONTS.strong,
    )
    style.map(
        "Accent.TButton",
        background=[
            ("disabled", palette.surface_alt),
            ("pressed", palette.accent_hover),
            ("active", palette.accent_hover),
        ],
        foreground=[("disabled", palette.text_faint)],
        bordercolor=[("disabled", palette.border)],
    )

    style.configure(
        "Danger.TButton",
        background=palette.surface_alt,
        foreground=palette.danger,
        bordercolor=palette.border,
        relief="flat",
        borderwidth=1,
        padding=(12, 7),
    )
    style.map(
        "Danger.TButton",
        background=[("active", palette.danger), ("pressed", palette.danger)],
        foreground=[("active", "#ffffff"), ("pressed", "#ffffff"), ("disabled", palette.text_faint)],
    )

    style.configure(
        "Ghost.TButton",
        background=palette.surface_alt,
        foreground=palette.text_muted,
        bordercolor=palette.border,
        lightcolor=palette.surface_alt,
        darkcolor=palette.surface_alt,
        relief="flat",
        borderwidth=1,
        padding=(10, 5),
        font=FONTS.small,
    )
    style.map(
        "Ghost.TButton",
        background=[("active", palette.border), ("pressed", palette.border)],
        foreground=[("active", palette.text)],
        bordercolor=[("active", palette.accent)],
    )

    # --- Inputs ---------------------------------------------------------
    style.configure(
        "TEntry",
        fieldbackground=palette.field,
        foreground=palette.text,
        bordercolor=palette.border,
        lightcolor=palette.border,
        darkcolor=palette.border,
        insertcolor=palette.text,
        padding=(8, 6),
        borderwidth=1,
        relief="flat",
    )
    style.map(
        "TEntry",
        bordercolor=[("focus", palette.accent)],
        lightcolor=[("focus", palette.accent)],
        fieldbackground=[("disabled", palette.surface_alt)],
        foreground=[("disabled", palette.text_faint)],
    )

    style.configure(
        "TCombobox",
        fieldbackground=palette.field,
        background=palette.surface_alt,
        foreground=palette.text,
        arrowcolor=palette.text_muted,
        bordercolor=palette.border,
        lightcolor=palette.border,
        darkcolor=palette.border,
        insertcolor=palette.text,
        padding=(8, 5),
        borderwidth=1,
        relief="flat",
    )
    style.map(
        "TCombobox",
        fieldbackground=[("readonly", palette.field), ("disabled", palette.surface_alt)],
        foreground=[("disabled", palette.text_faint)],
        bordercolor=[("focus", palette.accent)],
        arrowcolor=[("active", palette.accent)],
    )

    style.configure(
        "TSpinbox",
        fieldbackground=palette.field,
        background=palette.surface_alt,
        foreground=palette.text,
        arrowcolor=palette.text_muted,
        bordercolor=palette.border,
        lightcolor=palette.border,
        darkcolor=palette.border,
        insertcolor=palette.text,
        padding=(6, 5),
        borderwidth=1,
        relief="flat",
    )
    style.map("TSpinbox", bordercolor=[("focus", palette.accent)], arrowcolor=[("active", palette.accent)])

    # clam's Checkbutton.indicator reads indicatorbackground (box fill),
    # indicatorforeground (the tick) and upper/lowerbordercolor. It does NOT
    # read `indicatorcolor` — setting that leaves the box unstyled.
    def configure_checkbutton(name: str, background: str, foreground: str, padding=(2, 3), **extra) -> None:
        style.configure(
            name,
            background=background,
            foreground=foreground,
            indicatorbackground=palette.indicator,
            indicatorforeground=palette.text,
            upperbordercolor=palette.indicator_border,
            lowerbordercolor=palette.indicator_border,
            bordercolor=palette.indicator_border,
            indicatormargin=(1, 1, 6, 1),
            focusthickness=1,
            padding=padding,
            **extra,
        )
        style.map(
            name,
            background=[("active", background)],
            # Checked: accent-filled box with a contrasting tick.
            indicatorbackground=[
                ("disabled", palette.surface_alt),
                ("selected", "pressed", palette.accent_hover),
                ("selected", palette.accent),
                ("pressed", palette.indicator),
            ],
            indicatorforeground=[
                ("disabled", palette.text_faint),
                ("selected", palette.accent_text),
            ],
            upperbordercolor=[("selected", palette.accent), ("active", palette.accent)],
            lowerbordercolor=[("selected", palette.accent), ("active", palette.accent)],
            foreground=[("disabled", palette.text_faint)],
        )

    configure_checkbutton("TCheckbutton", palette.surface, palette.text)
    configure_checkbutton("Day.TCheckbutton", palette.surface, palette.text, padding=(4, 4))
    # For checkbuttons that sit on the page background rather than inside a card.
    configure_checkbutton("OnBg.TCheckbutton", palette.bg, palette.text_muted, font=FONTS.small)

    style.configure(
        "TScale",
        background=palette.surface,
        troughcolor=palette.surface_alt,
        bordercolor=palette.border,
        lightcolor=palette.accent,
        darkcolor=palette.accent,
    )

    # --- Notebook -------------------------------------------------------
    style.configure("TNotebook", background=palette.bg, borderwidth=0, tabmargins=(0, 0, 0, 0))
    style.configure(
        "TNotebook.Tab",
        background=palette.bg,
        foreground=palette.text_muted,
        bordercolor=palette.bg,
        lightcolor=palette.bg,
        padding=(18, 9),
        font=FONTS.base,
    )
    style.map(
        "TNotebook.Tab",
        background=[("selected", palette.surface), ("active", palette.surface_alt)],
        foreground=[("selected", palette.accent), ("active", palette.text)],
        lightcolor=[("selected", palette.surface)],
        expand=[("selected", (0, 0, 0, 0))],
    )

    style.configure("Inner.TNotebook", background=palette.surface, borderwidth=0)
    style.configure(
        "Inner.TNotebook.Tab",
        background=palette.surface,
        foreground=palette.text_muted,
        padding=(14, 7),
        font=FONTS.small,
    )
    style.map(
        "Inner.TNotebook.Tab",
        background=[("selected", palette.surface_alt), ("active", palette.surface_alt)],
        foreground=[("selected", palette.accent)],
    )

    # --- Treeview -------------------------------------------------------
    style.configure(
        "Treeview",
        background=palette.surface,
        fieldbackground=palette.surface,
        foreground=palette.text,
        bordercolor=palette.border,
        borderwidth=0,
        rowheight=28,
        font=FONTS.base,
    )
    style.map(
        "Treeview",
        background=[("selected", palette.selection)],
        foreground=[("selected", palette.selection_text)],
    )
    style.configure(
        "Treeview.Heading",
        background=palette.surface_alt,
        foreground=palette.text_muted,
        relief="flat",
        borderwidth=0,
        padding=(8, 7),
        font=FONTS.small,
    )
    style.map("Treeview.Heading", background=[("active", palette.border)])

    # --- Scrollbars & progress -----------------------------------------
    for scrollbar in ("Vertical.TScrollbar", "Horizontal.TScrollbar"):
        style.configure(
            scrollbar,
            background=palette.border,
            troughcolor=palette.surface_alt,
            bordercolor=palette.surface_alt,
            arrowcolor=palette.text_muted,
            lightcolor=palette.border,
            darkcolor=palette.border,
            relief="flat",
            borderwidth=0,
        )
        style.map(scrollbar, background=[("active", palette.text_faint)])

    style.configure(
        "TProgressbar",
        background=palette.accent,
        troughcolor=palette.surface_alt,
        bordercolor=palette.surface_alt,
        lightcolor=palette.accent,
        darkcolor=palette.accent,
    )

    style.configure(
        "TLabelframe",
        background=palette.surface,
        bordercolor=palette.border,
        lightcolor=palette.border,
        darkcolor=palette.border,
        borderwidth=1,
        relief="solid",
    )
    style.configure("TLabelframe.Label", background=palette.surface, foreground=palette.text_muted, font=FONTS.small)


def text_widget_options(palette: Palette, mono: bool = False) -> dict:
    """Colours for classic tk.Text widgets, which ttk styling does not reach."""
    return {
        "background": palette.field,
        "foreground": palette.text,
        "insertbackground": palette.accent,
        "selectbackground": palette.selection,
        "selectforeground": palette.selection_text,
        "highlightthickness": 1,
        "highlightbackground": palette.border,
        "highlightcolor": palette.accent,
        "borderwidth": 0,
        "relief": "flat",
        "padx": 8,
        "pady": 6,
        "font": FONTS.mono if mono else FONTS.base,
    }


def listbox_options(palette: Palette) -> dict:
    return {
        "background": palette.field,
        "foreground": palette.text,
        "selectbackground": palette.selection,
        "selectforeground": palette.selection_text,
        "highlightthickness": 1,
        "highlightbackground": palette.border,
        "highlightcolor": palette.accent,
        "borderwidth": 0,
        "relief": "flat",
        "activestyle": "none",
        "font": FONTS.base,
    }
