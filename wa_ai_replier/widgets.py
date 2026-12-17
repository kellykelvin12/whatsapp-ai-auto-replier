"""Small reusable building blocks so every tab is laid out the same way."""

from __future__ import annotations

import tkinter as tk
from tkinter import ttk

from .theme import SPACE_MD, SPACE_SM, SPACE_XS, Palette


class Card(ttk.Frame):
    """A bordered panel with an optional title and hint line.

    Use ``card.body`` as the parent for content; the outer frame owns the
    border and padding so callers never repeat those values.
    """

    def __init__(self, master, title: str = "", hint: str = "", **kwargs):
        super().__init__(master, style="Card.TFrame", **kwargs)
        self.columnconfigure(0, weight=1)
        row = 0
        if title:
            header = ttk.Frame(self, style="CardBody.TFrame")
            header.grid(row=row, column=0, sticky="ew", padx=SPACE_MD, pady=(SPACE_MD, 0))
            header.columnconfigure(0, weight=1)
            self.title_label = ttk.Label(header, text=title, style="CardTitle.TLabel")
            self.title_label.grid(row=0, column=0, sticky="w")
            self.header = header
            row += 1
            if hint:
                self.hint_label = ttk.Label(self, text=hint, style="CardHint.TLabel", wraplength=760, justify="left")
                self.hint_label.grid(row=row, column=0, sticky="ew", padx=SPACE_MD, pady=(2, 0))
                row += 1
        self.body = ttk.Frame(self, style="CardBody.TFrame")
        self.body.grid(row=row, column=0, sticky="nsew", padx=SPACE_MD, pady=SPACE_MD)
        self.rowconfigure(row, weight=1)
        self.body.columnconfigure(0, weight=1)


class ScrollableFrame(ttk.Frame):
    """Vertically scrollable container. Put content in ``.content``."""

    def __init__(self, master, palette: Palette, surface: bool = False, **kwargs):
        super().__init__(master, **kwargs)
        self.surface = surface
        self.columnconfigure(0, weight=1)
        self.rowconfigure(0, weight=1)

        self.canvas = tk.Canvas(
            self,
            highlightthickness=0,
            borderwidth=0,
            background=palette.surface if surface else palette.bg,
        )
        self.canvas.grid(row=0, column=0, sticky="nsew")
        self.scrollbar = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        self.scrollbar.grid(row=0, column=1, sticky="ns")
        self.canvas.configure(yscrollcommand=self.scrollbar.set)

        # The content frame must match the canvas, or labels sitting directly on
        # it show up as patches of the wrong shade.
        self.content = ttk.Frame(self, style="CardBody.TFrame" if surface else "TFrame")
        self._window = self.canvas.create_window((0, 0), window=self.content, anchor="nw")

        self.content.bind("<Configure>", self._on_content_configure)
        self.canvas.bind("<Configure>", self._on_canvas_configure)
        self.canvas.bind("<Enter>", lambda _: self._bind_wheel())
        self.canvas.bind("<Leave>", lambda _: self._unbind_wheel())

    def set_palette(self, palette: Palette) -> None:
        self.canvas.configure(background=palette.surface if self.surface else palette.bg)

    def _on_content_configure(self, _event=None) -> None:
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))
        self._sync_scrollbar()

    def _on_canvas_configure(self, event) -> None:
        self.canvas.itemconfigure(self._window, width=event.width)
        self._sync_scrollbar()

    def _sync_scrollbar(self) -> None:
        """Hide the scrollbar when everything already fits."""
        needed = self.content.winfo_reqheight() > self.canvas.winfo_height()
        if needed and not self.scrollbar.winfo_ismapped():
            self.scrollbar.grid(row=0, column=1, sticky="ns")
        elif not needed and self.scrollbar.winfo_ismapped():
            self.scrollbar.grid_remove()

    def _bind_wheel(self) -> None:
        self.canvas.bind_all("<MouseWheel>", self._on_wheel)
        self.canvas.bind_all("<Button-4>", self._on_wheel)
        self.canvas.bind_all("<Button-5>", self._on_wheel)

    def _unbind_wheel(self) -> None:
        self.canvas.unbind_all("<MouseWheel>")
        self.canvas.unbind_all("<Button-4>")
        self.canvas.unbind_all("<Button-5>")

    def _on_wheel(self, event) -> None:
        if self.content.winfo_reqheight() <= self.canvas.winfo_height():
            return
        if event.num == 4:
            delta = -1
        elif event.num == 5:
            delta = 1
        else:
            delta = -1 if event.delta > 0 else 1
        self.canvas.yview_scroll(delta, "units")


def label_column(parent) -> None:
    """Set up a two-column 'label | control' grid.

    ``Card`` gives its body column 0 a weight so full-width content can expand.
    Label/control rows need the opposite: a fixed label column and a growing
    control column, otherwise the two share the space and the labels float in
    the middle of the card.
    """
    parent.columnconfigure(0, weight=0)
    parent.columnconfigure(1, weight=1)


def field_row(
    parent,
    row: int,
    label: str,
    widget: tk.Widget,
    hint: str = "",
    label_width: int = 20,
    stretch: bool = True,
) -> int:
    """Lay out a label + control pair on one grid row. Returns the next row."""
    ttk.Label(parent, text=label, style="CardText.TLabel", width=label_width, anchor="w").grid(
        row=row, column=0, sticky="w", padx=(0, SPACE_MD), pady=SPACE_XS
    )
    widget.grid(row=row, column=1, sticky="ew" if stretch else "w", pady=SPACE_XS)
    if hint:
        ttk.Label(parent, text=hint, style="FieldHint.TLabel", wraplength=520, justify="left").grid(
            row=row + 1, column=1, sticky="w", pady=(0, SPACE_SM)
        )
        return row + 2
    return row + 1
