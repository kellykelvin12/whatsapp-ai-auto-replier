from __future__ import annotations

import queue
import subprocess
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk

from . import __version__
from .ai_providers import (
    AIProviderError,
    discover_ollama_models,
    list_provider_models,
    provider_from_config,
    provider_label,
    provider_label_to_key,
    provider_options,
    provider_spec,
    suggested_models,
)
from .config import AppConfig, ProviderConfig, load_config, save_config
from .prompt_builder import PromptContext, build_messages, speaker_names, strip_speaker_prefix
from .scheduler import describe_schedule, parse_hhmm
from .storage import (
    ContactExampleStore,
    ContactProfile,
    ContactProfileStore,
    RuntimeState,
    default_paths,
    ensure_paths,
)
from .theme import (
    SPACE_LG,
    SPACE_MD,
    SPACE_SM,
    SPACE_XS,
    apply_palette,
    listbox_options,
    resolve_theme,
    text_widget_options,
)
from .widgets import Card, ScrollableFrame, field_row, label_column
from .whatsapp_driver import WhatsAppDriver, short_error
from .worker import AutoReplyService, ReplyDraft

DAY_NAMES = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
MAX_LOG_LINES = 2000

# Status text -> pill style. Anything unmatched falls back to the idle style.
STATUS_STYLES = {
    "running": "PillRunning.TLabel",
    "linked": "PillRunning.TLabel",
    "stopping": "PillWarn.TLabel",
    "opening whatsapp": "PillWarn.TLabel",
    "whatsapp browser open": "PillWarn.TLabel",
    "not linked": "PillError.TLabel",
    "browser closed": "PillError.TLabel",
    "action failed": "PillError.TLabel",
    "logged out": "PillError.TLabel",
}


class AutoReplyApp:
    def __init__(self):
        self.paths = default_paths()
        ensure_paths(self.paths)
        self.config = load_config(self.paths.config_path)
        self.contact_store = ContactExampleStore(self.paths.contacts_dir)
        self.profile_store = ContactProfileStore(self.paths.profiles_dir)
        self.runtime_state = RuntimeState(self.paths.runtime_state_path)
        self.event_queue: queue.Queue[tuple[str, object]] = queue.Queue()

        self.contacts: list[str] = []
        self.visible_contacts: list[str] = []
        self.pending_drafts: dict[str, ReplyDraft] = {}
        self.active_draft: ReplyDraft | None = None
        self._busy_count = 0

        # Classic tk widgets are not reachable by ttk styling, so they are
        # registered here and recoloured by hand whenever the theme changes.
        self._themed_texts: list[tuple[tk.Text, bool]] = []
        self._themed_listboxes: list[tk.Listbox] = []
        self._themed_scrollables: list[ScrollableFrame] = []

        self.root = tk.Tk()
        self.root.title(f"WhatsApp AI Auto Replier {__version__}")
        self.root.geometry("1180x820")
        self.root.minsize(1000, 700)
        self.palette = resolve_theme(self.config.theme)

        self.driver = WhatsAppDriver(
            profile_dir=self.paths.browser_profile_dir,
            browser=self.config.whatsapp.browser,
            logger=self.log,
        )
        self.service = AutoReplyService(
            config_getter=lambda: self.config,
            driver=self.driver,
            contact_store=self.contact_store,
            profile_store=self.profile_store,
            runtime_state=self.runtime_state,
            event_callback=self.enqueue_event,
        )

        self._build_variables()
        self._build_ui()
        self.apply_theme()
        self.refresh_summaries()
        self.log(f"App version {__version__} running from {self.paths.root}")
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)
        self.root.bind("<F5>", lambda _: self.refresh_contacts())
        self.root.after(150, self.process_events)
        if not self.config.first_run_complete:
            self.root.after(500, self.show_first_run_wizard)

    def run(self) -> None:
        self.root.mainloop()

    # ------------------------------------------------------------------
    # Variables
    # ------------------------------------------------------------------
    def _build_variables(self) -> None:
        provider = self.config.provider
        self.provider_var = tk.StringVar(value=provider_label(provider.provider))
        self.model_var = tk.StringVar(value=provider.model)
        self.api_key_var = tk.StringVar(value=provider.api_key)
        self.base_url_var = tk.StringVar(value=provider.base_url)
        self.temperature_var = tk.DoubleVar(value=provider.temperature)
        self.temperature_label_var = tk.StringVar(value=f"{provider.temperature:.2f}")
        self.max_tokens_var = tk.StringVar(value=str(provider.max_tokens))
        self.request_timeout_var = tk.StringVar(value=str(provider.request_timeout_seconds))
        self.provider_notes_var = tk.StringVar(value=provider_spec(provider.provider).notes)

        schedule = self.config.schedule
        self.schedule_enabled_var = tk.BooleanVar(value=schedule.enabled)
        self.start_time_var = tk.StringVar(value=schedule.start_time)
        self.end_time_var = tk.StringVar(value=schedule.end_time)
        self.day_vars = [tk.BooleanVar(value=day in schedule.days) for day in range(7)]

        safety = self.config.safety
        self.theme_var = tk.StringVar(value=self.config.theme)
        self.browser_var = tk.StringVar(value=self.config.whatsapp.browser)
        self.auto_send_var = tk.BooleanVar(value=safety.auto_send)
        self.reply_groups_var = tk.BooleanVar(value=safety.reply_to_groups)
        self.strict_group_protection_var = tk.BooleanVar(value=safety.strict_group_protection)
        self.ignore_existing_var = tk.BooleanVar(value=safety.ignore_existing_on_start)
        self.disclose_ai_var = tk.BooleanVar(value=safety.disclose_ai)
        self.cooldown_var = tk.StringVar(value=str(safety.cooldown_seconds))
        self.max_hour_var = tk.StringVar(value=str(safety.max_replies_per_chat_per_hour))
        self.scan_recent_var = tk.StringVar(value=str(safety.scan_recent_chats))
        self.max_incoming_var = tk.StringVar(value=str(safety.max_incoming_messages))
        self.poll_seconds_var = tk.StringVar(value=str(self.config.whatsapp.poll_seconds))
        self.typing_delay_var = tk.StringVar(value=str(safety.typing_delay_seconds))

        self.bot_indicator_enabled_var = tk.BooleanVar(value=safety.bot_indicator_enabled)
        self.bot_indicator_text_var = tk.StringVar(value=safety.bot_indicator_text)
        self.bot_indicator_position_var = tk.StringVar(value=safety.bot_indicator_position)

        self.status_var = tk.StringVar(value="Idle")
        self.schedule_summary_var = tk.StringVar(value=describe_schedule(schedule))
        self.schedule_preview_var = tk.StringVar(value=describe_schedule(schedule))
        self.connection_var = tk.StringVar(value="Not checked yet")
        self.mode_var = tk.StringVar(value="")
        self.counters_var = tk.StringVar(value="")
        self.contact_count_var = tk.StringVar(value="No contacts loaded")
        self.contact_filter_var = tk.StringVar()
        self.selected_contact_var = tk.StringVar(value="No contact selected")
        self.selected_contact_badges_var = tk.StringVar(value="")
        self.draft_header_var = tk.StringVar(value="Select a pending reply to review it")
        self.footer_var = tk.StringVar(value="Ready")
        self.autoscroll_var = tk.BooleanVar(value=True)
        self.show_key_var = tk.BooleanVar(value=False)

        self.temperature_var.trace_add(
            "write", lambda *_: self.temperature_label_var.set(f"{self.temperature_var.get():.2f}")
        )

    # ------------------------------------------------------------------
    # Layout
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        self.root.columnconfigure(0, weight=1)
        self.root.rowconfigure(1, weight=1)

        self._build_header()

        self.notebook = ttk.Notebook(self.root)
        self.notebook.grid(row=1, column=0, sticky="nsew", padx=SPACE_MD, pady=(SPACE_SM, 0))

        self._build_control_tab()
        self._build_ai_tab()
        self._build_contacts_tab()
        self._build_schedule_tab()
        self._build_settings_tab()
        self._build_logs_tab()

        self._build_status_bar()

        # Wired only once every widget exists, so the first write cannot fire
        # into a half-built contacts tab.
        self.contact_filter_var.trace_add("write", lambda *_: self.render_contact_list())

    def _build_header(self) -> None:
        header = ttk.Frame(self.root, style="Header.TFrame", padding=(SPACE_LG, SPACE_MD))
        header.grid(row=0, column=0, sticky="ew")
        header.columnconfigure(1, weight=1)

        titles = ttk.Frame(header, style="Header.TFrame")
        titles.grid(row=0, column=0, sticky="w")
        ttk.Label(titles, text="WhatsApp AI Auto Replier", style="Title.TLabel").grid(row=0, column=0, sticky="w")
        ttk.Label(
            titles,
            text=f"v{__version__}  ·  local, on this machine only",
            style="Subtitle.TLabel",
        ).grid(row=1, column=0, sticky="w", pady=(2, 0))

        right = ttk.Frame(header, style="Header.TFrame")
        right.grid(row=0, column=2, sticky="e")

        self.busy_bar = ttk.Progressbar(right, mode="indeterminate", length=90)
        self.busy_bar.grid(row=0, column=0, padx=(0, SPACE_MD))
        self.busy_bar.grid_remove()

        self.status_pill = ttk.Label(right, textvariable=self.status_var, style="PillIdle.TLabel", anchor="center")
        self.status_pill.grid(row=0, column=1)
        ttk.Label(right, textvariable=self.schedule_summary_var, style="Subtitle.TLabel").grid(
            row=1, column=1, sticky="e", pady=(4, 0)
        )

    def _build_status_bar(self) -> None:
        bar = ttk.Frame(self.root, style="StatusBar.TFrame", padding=(SPACE_MD, SPACE_SM))
        bar.grid(row=2, column=0, sticky="ew")
        bar.columnconfigure(0, weight=1)
        ttk.Label(bar, textvariable=self.footer_var, style="StatusBar.TLabel", anchor="w").grid(row=0, column=0, sticky="ew")
        ttk.Label(bar, textvariable=self.counters_var, style="StatusBar.TLabel", anchor="e").grid(row=0, column=1, sticky="e")

    # ------------------------------------------------------------------
    # Control tab
    # ------------------------------------------------------------------
    def _build_control_tab(self) -> None:
        frame = ttk.Frame(self.notebook, padding=SPACE_MD)
        self.notebook.add(frame, text="Control")
        frame.columnconfigure(0, weight=1, uniform="control")
        frame.columnconfigure(1, weight=1, uniform="control")
        frame.rowconfigure(1, weight=1)

        connection = Card(
            frame,
            title="WhatsApp connection",
            hint="Link this app to your own WhatsApp account through WhatsApp Web.",
        )
        connection.grid(row=0, column=0, sticky="nsew", padx=(0, SPACE_SM))
        body = connection.body
        ttk.Label(body, textvariable=self.connection_var, style="Accent.TLabel").grid(row=0, column=0, sticky="w")
        buttons = ttk.Frame(body, style="CardBody.TFrame")
        buttons.grid(row=1, column=0, sticky="ew", pady=(SPACE_MD, 0))
        for index in range(2):
            buttons.columnconfigure(index, weight=1)
        ttk.Button(buttons, text="Open QR login", command=self.open_qr_login, style="Accent.TButton").grid(
            row=0, column=0, sticky="ew", padx=(0, SPACE_XS), pady=(0, SPACE_XS)
        )
        ttk.Button(buttons, text="Link by phone", command=self.phone_number_login).grid(
            row=0, column=1, sticky="ew", pady=(0, SPACE_XS)
        )
        ttk.Button(buttons, text="Check login", command=self.check_login).grid(
            row=1, column=0, sticky="ew", padx=(0, SPACE_XS)
        )
        ttk.Button(buttons, text="Log out", command=self.logout, style="Danger.TButton").grid(row=1, column=1, sticky="ew")

        automation = Card(
            frame,
            title="Automation",
            hint="Start polling WhatsApp for new incoming messages.",
        )
        automation.grid(row=0, column=1, sticky="nsew", padx=(SPACE_SM, 0))
        body = automation.body
        ttk.Label(body, textvariable=self.mode_var, style="Accent.TLabel").grid(row=0, column=0, sticky="w")
        buttons = ttk.Frame(body, style="CardBody.TFrame")
        buttons.grid(row=1, column=0, sticky="ew", pady=(SPACE_MD, 0))
        for index in range(2):
            buttons.columnconfigure(index, weight=1)
        self.start_button = ttk.Button(buttons, text="Start", command=self.start_service, style="Accent.TButton")
        self.start_button.grid(row=0, column=0, sticky="ew", padx=(0, SPACE_XS), pady=(0, SPACE_XS))
        self.stop_button = ttk.Button(buttons, text="Stop", command=self.stop_service)
        self.stop_button.grid(row=0, column=1, sticky="ew", pady=(0, SPACE_XS))
        ttk.Button(buttons, text="Refresh contacts  (F5)", command=self.refresh_contacts).grid(
            row=1, column=0, columnspan=2, sticky="ew"
        )

        pending = Card(frame, title="Pending replies")
        pending.grid(row=1, column=0, columnspan=2, sticky="nsew", pady=(SPACE_MD, 0))
        body = pending.body
        body.rowconfigure(0, weight=3)
        body.rowconfigure(1, weight=4)
        body.columnconfigure(0, weight=1)

        tree_wrap = ttk.Frame(body, style="CardBody.TFrame")
        tree_wrap.grid(row=0, column=0, sticky="nsew")
        tree_wrap.rowconfigure(0, weight=1)
        tree_wrap.columnconfigure(0, weight=1)
        self.pending_tree = ttk.Treeview(
            tree_wrap,
            columns=("contact", "received", "preview"),
            show="headings",
            height=6,
            selectmode="browse",
        )
        self.pending_tree.heading("contact", text="Contact", anchor="w")
        self.pending_tree.heading("received", text="Created", anchor="center")
        self.pending_tree.heading("preview", text="Draft reply", anchor="w")
        self.pending_tree.column("contact", width=220, minwidth=140, anchor="w", stretch=False)
        self.pending_tree.column("received", width=90, minwidth=80, anchor="center", stretch=False)
        self.pending_tree.column("preview", width=620, minwidth=240)
        self.pending_tree.grid(row=0, column=0, sticky="nsew")
        self.pending_tree.bind("<<TreeviewSelect>>", lambda _: self.load_selected_draft())
        scrollbar = ttk.Scrollbar(tree_wrap, orient="vertical", command=self.pending_tree.yview)
        scrollbar.grid(row=0, column=1, sticky="ns")
        self.pending_tree.configure(yscrollcommand=scrollbar.set)

        editor = ttk.Frame(body, style="CardBody.TFrame")
        editor.grid(row=1, column=0, sticky="nsew", pady=(SPACE_MD, 0))
        editor.columnconfigure(0, weight=1, uniform="draft")
        editor.columnconfigure(1, weight=1, uniform="draft")
        editor.rowconfigure(2, weight=1)

        ttk.Label(editor, textvariable=self.draft_header_var, style="CardTitle.TLabel").grid(
            row=0, column=0, columnspan=2, sticky="w", pady=(0, SPACE_SM)
        )
        ttk.Label(editor, text="Their message", style="CardHint.TLabel").grid(row=1, column=0, sticky="w")
        ttk.Label(editor, text="Draft reply — edit before sending", style="CardHint.TLabel").grid(
            row=1, column=1, sticky="w", padx=(SPACE_SM, 0)
        )
        self.incoming_text = self._make_text(editor, height=5, state="disabled")
        self.incoming_text.grid(row=2, column=0, sticky="nsew", pady=(SPACE_XS, 0))
        self.draft_text = self._make_text(editor, height=5)
        self.draft_text.grid(row=2, column=1, sticky="nsew", padx=(SPACE_SM, 0), pady=(SPACE_XS, 0))

        actions = ttk.Frame(editor, style="CardBody.TFrame")
        actions.grid(row=3, column=0, columnspan=2, sticky="e", pady=(SPACE_SM, 0))
        self.approve_button = ttk.Button(
            actions, text="Approve and send", command=self.approve_selected_draft, style="Accent.TButton"
        )
        self.approve_button.pack(side="left", padx=(0, SPACE_SM))
        ttk.Button(actions, text="Regenerate", command=self.regenerate_selected_draft).pack(side="left", padx=(0, SPACE_SM))
        ttk.Button(actions, text="Discard", command=self.discard_selected_draft, style="Danger.TButton").pack(side="left")

    # ------------------------------------------------------------------
    # AI tab
    # ------------------------------------------------------------------
    def _build_ai_tab(self) -> None:
        scroller = self._make_scrollable(self.notebook)
        self.notebook.add(scroller, text="AI")
        frame = scroller.content
        frame.configure(padding=SPACE_MD)
        frame.columnconfigure(0, weight=1)

        provider_card = Card(
            frame,
            title="Provider",
            hint="Ollama runs locally and needs no key. Cloud providers need an API key and a model name.",
        )
        provider_card.grid(row=0, column=0, sticky="ew")
        body = provider_card.body
        label_column(body)

        row = 0
        self.provider_combo = ttk.Combobox(
            body,
            textvariable=self.provider_var,
            values=[label for _, label in provider_options()],
            state="readonly",
        )
        self.provider_combo.bind("<<ComboboxSelected>>", lambda _: self.on_provider_changed())
        row = field_row(body, row, "Provider", self.provider_combo)

        model_wrap = ttk.Frame(body, style="CardBody.TFrame")
        model_wrap.columnconfigure(0, weight=1)
        self.model_combo = ttk.Combobox(model_wrap, textvariable=self.model_var)
        self.model_combo.grid(row=0, column=0, sticky="ew")
        ttk.Button(model_wrap, text="Scan models", command=self.scan_models).grid(row=0, column=1, padx=(SPACE_SM, 0))
        row = field_row(body, row, "Model", model_wrap)

        key_wrap = ttk.Frame(body, style="CardBody.TFrame")
        key_wrap.columnconfigure(0, weight=1)
        self.api_key_entry = ttk.Entry(key_wrap, textvariable=self.api_key_var, show="•")
        self.api_key_entry.grid(row=0, column=0, sticky="ew")
        ttk.Checkbutton(
            key_wrap, text="Show", variable=self.show_key_var, command=self.toggle_key_visibility
        ).grid(row=0, column=1, padx=(SPACE_SM, 0))
        row = field_row(
            body,
            row,
            "API key",
            key_wrap,
            hint="Stored in plain text in data/config.json on this machine. Leave empty to use the provider's environment variable.",
        )

        url_wrap = ttk.Frame(body, style="CardBody.TFrame")
        url_wrap.columnconfigure(0, weight=1)
        ttk.Entry(url_wrap, textvariable=self.base_url_var).grid(row=0, column=0, sticky="ew")
        ttk.Button(url_wrap, text="Reset", command=self.reset_base_url, style="Ghost.TButton").grid(
            row=0, column=1, padx=(SPACE_SM, 0)
        )
        row = field_row(body, row, "Base URL", url_wrap)

        ttk.Label(body, textvariable=self.provider_notes_var, style="FieldHint.TLabel", wraplength=720, justify="left").grid(
            row=row, column=0, columnspan=2, sticky="w", pady=(SPACE_SM, 0)
        )

        generation = Card(frame, title="Generation", hint="How the model writes replies.")
        generation.grid(row=1, column=0, sticky="ew", pady=(SPACE_MD, 0))
        body = generation.body
        label_column(body)

        temp_wrap = ttk.Frame(body, style="CardBody.TFrame")
        temp_wrap.columnconfigure(0, weight=1)
        ttk.Scale(temp_wrap, from_=0.0, to=1.5, variable=self.temperature_var, orient="horizontal").grid(
            row=0, column=0, sticky="ew"
        )
        ttk.Label(temp_wrap, textvariable=self.temperature_label_var, style="CardText.TLabel", width=5).grid(
            row=0, column=1, padx=(SPACE_SM, 0)
        )
        row = field_row(
            body, 0, "Temperature", temp_wrap, hint="Lower is more predictable, higher is more varied."
        )
        row = field_row(
            body,
            row,
            "Max tokens",
            ttk.Spinbox(body, textvariable=self.max_tokens_var, from_=16, to=8000, increment=50, width=12),
            hint="Upper bound on reply length.",
            stretch=False,
        )
        field_row(
            body,
            row,
            "AI timeout (seconds)",
            ttk.Spinbox(body, textvariable=self.request_timeout_var, from_=30, to=900, increment=30, width=12),
            hint="Raise this if a large local model needs longer to answer.",
            stretch=False,
        )

        actions = ttk.Frame(frame)
        actions.grid(row=2, column=0, sticky="e", pady=(SPACE_MD, 0))
        ttk.Button(actions, text="Test AI", command=self.test_ai).pack(side="left", padx=(0, SPACE_SM))
        ttk.Button(actions, text="Save AI settings", command=self.save_ai_settings, style="Accent.TButton").pack(side="left")

    # ------------------------------------------------------------------
    # Contacts tab
    # ------------------------------------------------------------------
    def _build_contacts_tab(self) -> None:
        frame = ttk.Frame(self.notebook, padding=SPACE_MD)
        self.notebook.add(frame, text="Contacts")
        frame.columnconfigure(1, weight=1)
        frame.rowconfigure(0, weight=1)

        list_card = Card(frame, title="Chats")
        list_card.grid(row=0, column=0, sticky="nsew", padx=(0, SPACE_MD))
        body = list_card.body
        body.rowconfigure(2, weight=1)
        body.columnconfigure(0, weight=1)

        search = ttk.Frame(body, style="CardBody.TFrame")
        search.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, SPACE_SM))
        search.columnconfigure(0, weight=1)
        ttk.Entry(search, textvariable=self.contact_filter_var).grid(row=0, column=0, sticky="ew")
        ttk.Button(
            search, text="Clear", style="Ghost.TButton", command=lambda: self.contact_filter_var.set("")
        ).grid(row=0, column=1, padx=(SPACE_XS, 0))
        ttk.Label(body, text="Filter chats by name", style="FieldHint.TLabel").grid(
            row=1, column=0, columnspan=2, sticky="w", pady=(0, SPACE_XS)
        )

        self.contact_listbox = tk.Listbox(body, width=32, exportselection=False)
        self.contact_listbox.grid(row=2, column=0, sticky="nsew")
        self.contact_listbox.bind("<<ListboxSelect>>", lambda _: self.load_selected_contact_settings())
        self._themed_listboxes.append(self.contact_listbox)
        list_scroll = ttk.Scrollbar(body, orient="vertical", command=self.contact_listbox.yview)
        list_scroll.grid(row=2, column=1, sticky="ns")
        self.contact_listbox.configure(yscrollcommand=list_scroll.set)

        ttk.Label(body, textvariable=self.contact_count_var, style="CardHint.TLabel").grid(
            row=3, column=0, columnspan=2, sticky="w", pady=(SPACE_SM, 0)
        )
        buttons = ttk.Frame(body, style="CardBody.TFrame")
        buttons.grid(row=4, column=0, columnspan=2, sticky="ew", pady=(SPACE_SM, 0))
        buttons.columnconfigure(0, weight=1)
        buttons.columnconfigure(1, weight=1)
        ttk.Button(buttons, text="Refresh", command=self.refresh_contacts).grid(
            row=0, column=0, sticky="ew", padx=(0, SPACE_XS), pady=(0, SPACE_XS)
        )
        ttk.Button(buttons, text="Import TXT", command=self.import_example).grid(
            row=0, column=1, sticky="ew", pady=(0, SPACE_XS)
        )
        ttk.Button(buttons, text="Check chat type", command=self.check_selected_chat_type).grid(
            row=1, column=0, sticky="ew", padx=(0, SPACE_XS)
        )
        ttk.Button(buttons, text="Mute / unmute", command=self.toggle_mute_selected).grid(row=1, column=1, sticky="ew")

        detail = Card(frame, title="")
        detail.grid(row=0, column=1, sticky="nsew")
        body = detail.body
        body.rowconfigure(1, weight=1)
        body.columnconfigure(0, weight=1)

        head = ttk.Frame(body, style="CardBody.TFrame")
        head.grid(row=0, column=0, sticky="ew")
        head.columnconfigure(0, weight=1)
        ttk.Label(head, textvariable=self.selected_contact_var, style="CardTitle.TLabel").grid(row=0, column=0, sticky="w")
        ttk.Label(head, textvariable=self.selected_contact_badges_var, style="CardHint.TLabel").grid(
            row=1, column=0, sticky="w", pady=(2, 0)
        )

        contact_notebook = ttk.Notebook(body, style="Inner.TNotebook")
        contact_notebook.grid(row=1, column=0, sticky="nsew", pady=(SPACE_MD, 0))

        profile_scroller = self._make_scrollable(contact_notebook, surface=True)
        contact_notebook.add(profile_scroller, text="Reply profile")
        profile_tab = profile_scroller.content
        profile_tab.configure(padding=(0, SPACE_SM, SPACE_SM, 0))
        profile_tab.columnconfigure(0, weight=1)

        self.address_as_var = tk.StringVar()
        ttk.Label(profile_tab, text="What I call them", style="CardText.TLabel").grid(row=0, column=0, sticky="w")
        ttk.Entry(profile_tab, textvariable=self.address_as_var).grid(row=1, column=0, sticky="ew", pady=(2, SPACE_SM))

        def add_profile_text(label: str, hint: str, row: int, height: int) -> tuple[tk.Text, int]:
            ttk.Label(profile_tab, text=label, style="CardText.TLabel").grid(row=row, column=0, sticky="w")
            ttk.Label(profile_tab, text=hint, style="FieldHint.TLabel", wraplength=620, justify="left").grid(
                row=row + 1, column=0, sticky="w"
            )
            widget = self._make_text(profile_tab, height=height)
            widget.grid(row=row + 2, column=0, sticky="ew", pady=(2, SPACE_SM))
            return widget, row + 3

        row = 2
        self.relationship_text, row = add_profile_text(
            "Relationship and context", "Who they are to you and anything the model should assume.", row, 3
        )
        self.my_reply_style_text, row = add_profile_text(
            "How I reply to them", "Tone, length, and habits the reply should copy.", row, 4
        )
        self.their_message_style_text, row = add_profile_text(
            "How they message me", "Context for understanding them — not a style to imitate.", row, 4
        )
        self.typical_topics_text, row = add_profile_text(
            "Usual topics and context", "Recurring subjects, shared plans, running jokes.", row, 3
        )
        self.special_instructions_text, row = add_profile_text(
            "Special reply instructions", "Rules that always apply to this chat.", row, 4
        )
        self.boundaries_text, row = add_profile_text(
            "Things to avoid", "Topics or promises the reply must never make.", row, 3
        )
        ttk.Button(
            profile_tab, text="Save reply profile", command=self.save_contact_profile, style="Accent.TButton"
        ).grid(row=row, column=0, sticky="e", pady=(SPACE_SM, SPACE_MD))

        example_tab = ttk.Frame(contact_notebook, style="CardBody.TFrame", padding=(0, SPACE_SM, 0, 0))
        contact_notebook.add(example_tab, text="Example chat")
        example_tab.rowconfigure(1, weight=1)
        example_tab.columnconfigure(0, weight=1)
        ttk.Label(
            example_tab,
            text="Paste a real conversation so the model can copy how you actually talk to this person.",
            style="CardHint.TLabel",
            wraplength=680,
            justify="left",
        ).grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, SPACE_SM))
        self.example_text = self._make_text(example_tab, height=18)
        self.example_text.grid(row=1, column=0, sticky="nsew")
        text_scroll = ttk.Scrollbar(example_tab, orient="vertical", command=self.example_text.yview)
        text_scroll.grid(row=1, column=1, sticky="ns")
        self.example_text.configure(yscrollcommand=text_scroll.set)
        ttk.Button(example_tab, text="Save example chat", command=self.save_example, style="Accent.TButton").grid(
            row=2, column=0, columnspan=2, sticky="e", pady=(SPACE_SM, 0)
        )

    # ------------------------------------------------------------------
    # Schedule tab
    # ------------------------------------------------------------------
    def _build_schedule_tab(self) -> None:
        frame = ttk.Frame(self.notebook, padding=SPACE_MD)
        self.notebook.add(frame, text="Schedule")
        frame.columnconfigure(0, weight=1)

        card = Card(
            frame,
            title="Reply window",
            hint="Outside this window the auto replier stays idle. Drafts are not created either.",
        )
        card.grid(row=0, column=0, sticky="ew")
        body = card.body
        label_column(body)

        ttk.Checkbutton(
            body,
            text="Only allow replies during this schedule",
            variable=self.schedule_enabled_var,
            command=self.update_schedule_preview,
        ).grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, SPACE_MD))

        ttk.Label(body, text="Days", style="CardText.TLabel", width=20, anchor="w").grid(row=1, column=0, sticky="w")
        days = ttk.Frame(body, style="CardBody.TFrame")
        days.grid(row=1, column=1, sticky="w")
        for index, name in enumerate(DAY_NAMES):
            ttk.Checkbutton(
                days,
                text=name,
                variable=self.day_vars[index],
                style="Day.TCheckbutton",
                command=self.update_schedule_preview,
            ).grid(row=0, column=index, padx=(0, SPACE_SM))

        ttk.Label(body, text="Presets", style="CardText.TLabel", width=20, anchor="w").grid(row=2, column=0, sticky="w")
        presets = ttk.Frame(body, style="CardBody.TFrame")
        presets.grid(row=2, column=1, sticky="w", pady=(SPACE_SM, SPACE_MD))
        for label, days_value, start, end in (
            ("Every day", list(range(7)), "08:00", "22:00"),
            ("Weekdays", [0, 1, 2, 3, 4], "09:00", "18:00"),
            ("Evenings", list(range(7)), "18:00", "23:00"),
        ):
            ttk.Button(
                presets,
                text=label,
                style="Ghost.TButton",
                command=lambda d=days_value, s=start, e=end: self.apply_schedule_preset(d, s, e),
            ).pack(side="left", padx=(0, SPACE_SM))

        start_entry = ttk.Spinbox(body, textvariable=self.start_time_var, values=_time_choices(), width=10, wrap=True)
        start_entry.bind("<KeyRelease>", lambda _: self.update_schedule_preview())
        start_entry.configure(command=self.update_schedule_preview)
        field_row(body, 3, "Start time", start_entry, hint="24-hour HH:MM.", stretch=False)

        end_entry = ttk.Spinbox(body, textvariable=self.end_time_var, values=_time_choices(), width=10, wrap=True)
        end_entry.bind("<KeyRelease>", lambda _: self.update_schedule_preview())
        end_entry.configure(command=self.update_schedule_preview)
        field_row(
            body,
            5,
            "End time",
            end_entry,
            hint="An end time before the start time means the window runs overnight.",
            stretch=False,
        )

        ttk.Label(body, textvariable=self.schedule_preview_var, style="Accent.TLabel").grid(
            row=7, column=0, columnspan=2, sticky="w", pady=(SPACE_SM, 0)
        )

        ttk.Button(frame, text="Save schedule", command=self.save_schedule, style="Accent.TButton").grid(
            row=1, column=0, sticky="e", pady=(SPACE_MD, 0)
        )

    # ------------------------------------------------------------------
    # Settings tab
    # ------------------------------------------------------------------
    def _build_settings_tab(self) -> None:
        scroller = self._make_scrollable(self.notebook)
        self.notebook.add(scroller, text="Settings")
        frame = scroller.content
        frame.configure(padding=SPACE_MD)
        frame.columnconfigure(0, weight=1)

        appearance = Card(frame, title="Appearance and browser")
        appearance.grid(row=0, column=0, sticky="ew")
        body = appearance.body
        label_column(body)
        theme_combo = ttk.Combobox(
            body, textvariable=self.theme_var, values=["system", "light", "dark"], state="readonly", width=18
        )
        theme_combo.bind("<<ComboboxSelected>>", lambda _: self.on_theme_changed())
        row = field_row(
            body,
            0,
            "Theme",
            theme_combo,
            hint="'system' follows your Windows light/dark setting.",
            stretch=False,
        )
        field_row(
            body,
            row,
            "Browser",
            ttk.Combobox(body, textvariable=self.browser_var, values=["chrome", "edge"], state="readonly", width=18),
            hint="Takes effect the next time the WhatsApp browser is opened.",
            stretch=False,
        )

        about = Card(frame, title="About you", hint="Used as background for every reply. Keep it short and factual.")
        about.grid(row=1, column=0, sticky="ew", pady=(SPACE_MD, 0))
        self.bio_text = self._make_text(about.body, height=6)
        self.bio_text.insert("1.0", self.config.biography)
        self.bio_text.grid(row=0, column=0, sticky="ew")

        safety = Card(frame, title="Safety")
        safety.grid(row=2, column=0, sticky="ew", pady=(SPACE_MD, 0))
        body = safety.body
        body.columnconfigure(0, weight=1, uniform="safety")
        body.columnconfigure(1, weight=1, uniform="safety")
        checks = [
            (
                self.auto_send_var,
                "Send replies automatically",
                "Off means every reply waits for your approval on the Control tab.",
            ),
            (self.reply_groups_var, "Reply in group chats", "Leave off unless you really want group replies."),
            (
                self.strict_group_protection_var,
                "Strict group protection",
                "Skip any chat whose type cannot be confirmed as one-to-one.",
            ),
            (self.disclose_ai_var, "Allow AI disclosure", "Let the reply mention it is automated when that matters."),
            (
                self.ignore_existing_var,
                "Ignore existing messages on Start",
                "Only messages that arrive after you press Start get a reply.",
            ),
        ]
        for index, (variable, label, hint) in enumerate(checks):
            column = index % 2
            base_row = (index // 2) * 2
            ttk.Checkbutton(body, text=label, variable=variable, command=self.refresh_summaries).grid(
                row=base_row, column=column, sticky="w", padx=(0, SPACE_MD)
            )
            ttk.Label(body, text=hint, style="FieldHint.TLabel", wraplength=330, justify="left").grid(
                row=base_row + 1, column=column, sticky="w", padx=(20, SPACE_MD), pady=(0, SPACE_SM)
            )

        indicator_card = Card(
            frame,
            title="Bot indicator",
            hint="Optional label added to every sent reply so the recipient knows the message was AI-assisted.",
        )
        indicator_card.grid(row=3, column=0, sticky="ew", pady=(SPACE_MD, 0))
        ibody = indicator_card.body
        label_column(ibody)
        ttk.Checkbutton(
            ibody,
            text="Show bot indicator on replies",
            variable=self.bot_indicator_enabled_var,
        ).grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, SPACE_SM))
        field_row(
            ibody,
            1,
            "Indicator text",
            ttk.Entry(ibody, textvariable=self.bot_indicator_text_var, width=22),
            hint="Any text or emoji, e.g. 🤖 or [bot]",
            stretch=False,
        )
        field_row(
            ibody,
            2,
            "Position",
            ttk.Combobox(
                ibody,
                textvariable=self.bot_indicator_position_var,
                values=["start", "end"],
                state="readonly",
                width=10,
            ),
            hint="'start' prepends the indicator; 'end' appends it.",
            stretch=False,
        )

        timing = Card(frame, title="Timing and limits")
        timing.grid(row=4, column=0, sticky="ew", pady=(SPACE_MD, 0))
        body = timing.body
        for column in range(4):
            body.columnconfigure(column, weight=1 if column % 2 else 0)
        spinboxes = [
            ("Cooldown (seconds)", self.cooldown_var, 0, 3600, 5),
            ("Max replies per chat/hour", self.max_hour_var, 0, 120, 1),
            ("Poll interval (seconds)", self.poll_seconds_var, 2, 600, 1),
            ("Typing delay (seconds)", self.typing_delay_var, 0, 30, 0.5),
            ("Recent chats to scan", self.scan_recent_var, 1, 500, 5),
            ("Incoming messages per reply", self.max_incoming_var, 1, 20, 1),
        ]
        for index, (label, variable, low, high, step) in enumerate(spinboxes):
            row_index, column = divmod(index, 2)
            ttk.Label(body, text=label, style="CardText.TLabel", anchor="w").grid(
                row=row_index, column=column * 2, sticky="w", padx=(0, SPACE_SM), pady=SPACE_XS
            )
            ttk.Spinbox(body, textvariable=variable, from_=low, to=high, increment=step, width=10).grid(
                row=row_index, column=column * 2 + 1, sticky="w", padx=(0, SPACE_LG), pady=SPACE_XS
            )

        filters = Card(frame, title="Filters", hint="One entry per line.")
        filters.grid(row=5, column=0, sticky="ew", pady=(SPACE_MD, 0))
        body = filters.body
        body.columnconfigure(0, weight=1, uniform="filters")
        body.columnconfigure(1, weight=1, uniform="filters")
        ttk.Label(body, text="Opt-out keywords", style="CardText.TLabel").grid(row=0, column=0, sticky="w")
        ttk.Label(body, text="Never reply to these chats", style="CardText.TLabel").grid(
            row=0, column=1, sticky="w", padx=(SPACE_MD, 0)
        )
        ttk.Label(
            body,
            text="If a contact sends one of these, they are muted automatically.",
            style="FieldHint.TLabel",
            wraplength=340,
            justify="left",
        ).grid(row=1, column=0, sticky="w")
        ttk.Label(
            body,
            text="Exact chat names, matched case-insensitively.",
            style="FieldHint.TLabel",
            wraplength=340,
            justify="left",
        ).grid(row=1, column=1, sticky="w", padx=(SPACE_MD, 0))
        self.opt_out_text = self._make_text(body, height=5)
        self.opt_out_text.insert("1.0", "\n".join(self.config.safety.opt_out_keywords))
        self.opt_out_text.grid(row=2, column=0, sticky="nsew", pady=(SPACE_XS, 0))
        self.ignored_chats_text = self._make_text(body, height=5)
        self.ignored_chats_text.insert("1.0", "\n".join(self.config.safety.ignored_chat_names))
        self.ignored_chats_text.grid(row=2, column=1, sticky="nsew", padx=(SPACE_MD, 0), pady=(SPACE_XS, 0))

        actions = ttk.Frame(frame)
        actions.grid(row=6, column=0, sticky="e", pady=(SPACE_MD, 0))
        ttk.Button(actions, text="Open data folder", command=self.open_data_folder).pack(side="left", padx=(0, SPACE_SM))
        ttk.Button(actions, text="Save settings", command=self.save_settings, style="Accent.TButton").pack(side="left")

    # ------------------------------------------------------------------
    # Logs tab
    # ------------------------------------------------------------------
    def _build_logs_tab(self) -> None:
        frame = ttk.Frame(self.notebook, padding=SPACE_MD)
        self.notebook.add(frame, text="Logs")
        frame.rowconfigure(1, weight=1)
        frame.columnconfigure(0, weight=1)

        toolbar = ttk.Frame(frame)
        toolbar.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, SPACE_SM))
        toolbar.columnconfigure(0, weight=1)
        ttk.Label(
            toolbar,
            text="Also written to data\\logs\\app.log",
            style="Muted.TLabel",
        ).grid(row=0, column=0, sticky="w")
        ttk.Checkbutton(
            toolbar, text="Auto-scroll", variable=self.autoscroll_var, style="OnBg.TCheckbutton"
        ).grid(row=0, column=1, padx=(0, SPACE_SM))
        ttk.Button(toolbar, text="Copy", command=self.copy_logs, style="Ghost.TButton").grid(row=0, column=2)
        ttk.Button(toolbar, text="Open folder", command=self.open_log_folder, style="Ghost.TButton").grid(row=0, column=3)
        ttk.Button(toolbar, text="Clear", command=self.clear_logs, style="Ghost.TButton").grid(row=0, column=4)

        self.log_text = self._make_text(frame, height=20, state="disabled", mono=True)
        self.log_text.grid(row=1, column=0, sticky="nsew")
        scrollbar = ttk.Scrollbar(frame, orient="vertical", command=self.log_text.yview)
        scrollbar.grid(row=1, column=1, sticky="ns")
        self.log_text.configure(yscrollcommand=scrollbar.set)

    # ------------------------------------------------------------------
    # Widget helpers
    # ------------------------------------------------------------------
    def _make_text(self, parent, height: int, state: str = "normal", mono: bool = False) -> tk.Text:
        widget = tk.Text(parent, height=height, wrap="word", undo=True, **text_widget_options(self.palette, mono))
        if state != "normal":
            widget.configure(state=state)
        self._themed_texts.append((widget, mono))
        return widget

    def _make_scrollable(self, parent, surface: bool = False) -> ScrollableFrame:
        scroller = ScrollableFrame(parent, self.palette, surface=surface)
        self._themed_scrollables.append(scroller)
        return scroller

    # ------------------------------------------------------------------
    # Theme
    # ------------------------------------------------------------------
    def apply_theme(self) -> None:
        self.palette = resolve_theme(self.config.theme)
        apply_palette(self.root, self.palette)
        for widget, mono in self._themed_texts:
            state = str(widget.cget("state"))
            widget.configure(state="normal")
            widget.configure(**text_widget_options(self.palette, mono))
            widget.configure(state=state)
        for listbox in self._themed_listboxes:
            listbox.configure(**listbox_options(self.palette))
        for scroller in self._themed_scrollables:
            scroller.set_palette(self.palette)
        self.update_status_pill()

    def on_theme_changed(self) -> None:
        self.config.theme = self.theme_var.get()
        self.apply_theme()

    def update_status_pill(self) -> None:
        key = self.status_var.get().strip().lower()
        self.status_pill.configure(style=STATUS_STYLES.get(key, "PillIdle.TLabel"))

    # ------------------------------------------------------------------
    # First-run wizard
    # ------------------------------------------------------------------
    def show_first_run_wizard(self) -> None:
        wizard = tk.Toplevel(self.root)
        wizard.title("Set up your auto replier")
        wizard.geometry("720x640")
        wizard.minsize(640, 560)
        wizard.transient(self.root)
        wizard.configure(background=self.palette.bg)
        wizard.grab_set()
        wizard.columnconfigure(0, weight=1)
        wizard.rowconfigure(1, weight=1)

        head = ttk.Frame(wizard, style="Header.TFrame", padding=(SPACE_LG, SPACE_MD))
        head.grid(row=0, column=0, sticky="ew")
        ttk.Label(head, text="Welcome", style="Title.TLabel").grid(row=0, column=0, sticky="w")
        ttk.Label(
            head,
            text="Add a short biography, choose an AI model, then link WhatsApp. Everything here can be changed later.",
            style="Subtitle.TLabel",
            wraplength=640,
            justify="left",
        ).grid(row=1, column=0, sticky="w", pady=(4, 0))

        card = Card(wizard, title="Basics")
        card.grid(row=1, column=0, sticky="nsew", padx=SPACE_MD, pady=SPACE_MD)
        body = card.body
        label_column(body)
        body.rowconfigure(1, weight=1)

        provider_var = tk.StringVar(value=self.provider_var.get())
        model_var = tk.StringVar(value=self.model_var.get())
        api_var = tk.StringVar(value=self.api_key_var.get())
        base_var = tk.StringVar(value=self.base_url_var.get())
        auto_send_var = tk.BooleanVar(value=False)

        ttk.Label(body, text="Biography", style="CardText.TLabel").grid(row=0, column=0, sticky="nw", padx=(0, SPACE_MD))
        bio = tk.Text(body, height=6, wrap="word", undo=True, **text_widget_options(self.palette))
        bio.insert("1.0", self.config.biography)
        bio.grid(row=0, column=1, rowspan=2, sticky="nsew", pady=(0, SPACE_SM))

        provider_box = ttk.Combobox(
            body, textvariable=provider_var, values=[label for _, label in provider_options()], state="readonly"
        )
        row = field_row(body, 2, "Provider", provider_box)
        model_box = ttk.Combobox(body, textvariable=model_var, values=suggested_models(provider_label_to_key(provider_var.get())))
        row = field_row(body, row, "Model", model_box)
        row = field_row(body, row, "API key", ttk.Entry(body, textvariable=api_var, show="•"))
        row = field_row(body, row, "Base URL", ttk.Entry(body, textvariable=base_var))
        ttk.Checkbutton(
            body,
            text="Send replies automatically (leave off until you trust the setup)",
            variable=auto_send_var,
        ).grid(row=row, column=1, sticky="w", pady=SPACE_XS)

        def wizard_provider_changed() -> None:
            key = provider_label_to_key(provider_var.get())
            spec = provider_spec(key)
            base_var.set(spec.default_base_url)
            model_box.configure(values=suggested_models(key))
            if not model_var.get().strip():
                model_var.set(spec.example_model)

        provider_box.bind("<<ComboboxSelected>>", lambda _: wizard_provider_changed())

        def scan_wizard_models() -> None:
            key = provider_label_to_key(provider_var.get())
            if key != "ollama":
                messagebox.showinfo(
                    "Models",
                    "Only Ollama can be scanned before saving. Finish setup, then use Scan models on the AI tab.",
                    parent=wizard,
                )
                return
            models = discover_ollama_models(base_var.get() or "http://localhost:11434")
            if not models:
                messagebox.showwarning(
                    "Models", "No Ollama models were found. Is Ollama running and has a model been pulled?", parent=wizard
                )
                return
            model_box.configure(values=models)
            if not model_var.get():
                model_var.set(models[0])

        def finish() -> None:
            self.provider_var.set(provider_var.get())
            self.model_var.set(model_var.get())
            self.api_key_var.set(api_var.get())
            self.base_url_var.set(base_var.get())
            self.bio_text.delete("1.0", "end")
            self.bio_text.insert("1.0", bio.get("1.0", "end").strip())
            self.auto_send_var.set(auto_send_var.get())
            if not self.save_ai_settings(show_message=False):
                return
            if not self.save_settings(show_message=False):
                return
            self.config.first_run_complete = True
            save_config(self.paths.config_path, self.config)
            wizard.destroy()
            self.log("First run setup saved.")

        footer = ttk.Frame(wizard, padding=(SPACE_MD, 0, SPACE_MD, SPACE_MD))
        footer.grid(row=2, column=0, sticky="ew")
        ttk.Button(footer, text="Scan Ollama", command=scan_wizard_models).pack(side="left", padx=(0, SPACE_SM))
        ttk.Button(footer, text="Open QR login", command=self.open_qr_login).pack(side="left", padx=(0, SPACE_SM))
        ttk.Button(footer, text="Save and finish", command=finish, style="Accent.TButton").pack(side="right")

    # ------------------------------------------------------------------
    # AI actions
    # ------------------------------------------------------------------
    def on_provider_changed(self) -> None:
        key = provider_label_to_key(self.provider_var.get())
        spec = provider_spec(key)
        self.base_url_var.set(spec.default_base_url)
        self.model_combo.configure(values=suggested_models(key))
        self.provider_notes_var.set(spec.notes)
        if not self.model_var.get().strip():
            self.model_var.set(spec.example_model)

    def reset_base_url(self) -> None:
        self.base_url_var.set(provider_spec(provider_label_to_key(self.provider_var.get())).default_base_url)

    def toggle_key_visibility(self) -> None:
        self.api_key_entry.configure(show="" if self.show_key_var.get() else "•")

    def _provider_config_from_vars(self) -> ProviderConfig:
        try:
            temperature = float(self.temperature_var.get())
            max_tokens = int(float(self.max_tokens_var.get()))
            request_timeout = int(float(self.request_timeout_var.get()))
        except (ValueError, tk.TclError) as exc:
            raise ValueError(
                "Temperature must be a number, and max tokens and AI timeout must be whole numbers."
            ) from exc
        return ProviderConfig(
            provider=provider_label_to_key(self.provider_var.get()),
            model=self.model_var.get().strip(),
            api_key=self.api_key_var.get().strip(),
            base_url=self.base_url_var.get().strip(),
            temperature=temperature,
            max_tokens=max_tokens,
            request_timeout_seconds=request_timeout,
        )

    def save_ai_settings(self, show_message: bool = True) -> bool:
        try:
            provider = self._provider_config_from_vars()
        except ValueError as exc:
            messagebox.showerror("AI settings", str(exc))
            return False
        self.config.provider = provider
        save_config(self.paths.config_path, self.config)
        self._sync_provider_vars()
        self.log(f"AI settings saved: {provider_label(provider.provider)} / {provider.model or 'no model selected'}")
        if show_message:
            messagebox.showinfo("AI settings", "AI settings saved.")
        return True

    def _sync_provider_vars(self) -> None:
        """Reflect any clamping done by save_config back into the widgets."""
        provider = self.config.provider
        self.temperature_var.set(provider.temperature)
        self.max_tokens_var.set(str(provider.max_tokens))
        self.request_timeout_var.set(str(provider.request_timeout_seconds))

    def scan_models(self) -> None:
        if not self.save_ai_settings(show_message=False):
            return

        def work() -> None:
            models = list_provider_models(self.config.provider)
            self.enqueue_event("models", models)
            self.log(f"Found {len(models)} model(s).")

        self.run_in_thread(work, "Scanning models")

    def test_ai(self) -> None:
        if not self.save_ai_settings(show_message=False):
            return

        def work() -> None:
            messages = build_messages(
                PromptContext(
                    biography=self.config.biography,
                    contact_name="Test Contact",
                    incoming_messages=["Hey, are you free later?"],
                    recent_chat=[],
                    example_chat="",
                    safety=self.config.safety,
                )
            )
            reply = provider_from_config(self.config.provider).generate(messages)
            reply = strip_speaker_prefix(reply, speaker_names("Test Contact"))
            self.log(f"AI test reply: {reply}")
            self.enqueue_event("messagebox", ("AI test reply", reply or "The model returned an empty reply."))

        self.run_in_thread(work, "Testing AI")

    # ------------------------------------------------------------------
    # WhatsApp actions
    # ------------------------------------------------------------------
    def open_qr_login(self) -> None:
        if self.service.is_running:
            self.service.stop()
        self.enqueue_event("status", "Opening WhatsApp")

        def work() -> None:
            self.driver.open_for_qr_login()
            self.enqueue_event("status", "WhatsApp browser open")
            self.enqueue_event("connection", "Browser open — scan the QR code with your phone")

        self.run_in_thread(work, "Opening WhatsApp")

    def phone_number_login(self) -> None:
        number = simpledialog.askstring(
            "Phone linking",
            "Enter your phone number with country code, for example +2547...",
            parent=self.root,
        )
        if not number:
            return

        def work() -> None:
            result = self.driver.link_with_phone_number(number)
            self.log(result)
            self.enqueue_event("messagebox", ("Phone linking", result))

        self.run_in_thread(work, "Linking by phone")

    def check_login(self) -> None:
        def work() -> None:
            linked = self.driver.ensure_on_whatsapp(timeout=20)
            self.enqueue_event("status", "Linked" if linked else "Not linked")
            self.enqueue_event(
                "connection",
                "Linked and ready" if linked else "Not linked — open QR login and scan the code",
            )
            self.log("WhatsApp linked." if linked else "WhatsApp is not linked yet.")

        self.run_in_thread(work, "Checking login")

    def start_service(self) -> None:
        if not self.save_settings(show_message=False):
            return
        if not self.save_ai_settings(show_message=False):
            return
        if not self.config.provider.model.strip():
            messagebox.showwarning("Start", "Choose a model on the AI tab before starting.")
            return
        self.service.start()
        self.refresh_summaries()

    def stop_service(self) -> None:
        self.service.stop()

    def logout(self) -> None:
        if not messagebox.askyesno(
            "Log out",
            "Log this app out of WhatsApp Web? You will need to scan the QR code again.",
        ):
            return
        if self.service.is_running:
            self.service.stop()

        def work() -> None:
            result = self.driver.logout(clear_profile_fallback=True)
            self.log(result)
            self.enqueue_event("status", "Logged out")
            self.enqueue_event("connection", "Logged out")

        self.run_in_thread(work, "Logging out")

    def refresh_contacts(self) -> None:
        def work() -> None:
            chats = self.driver.get_chats(limit=max(50, self.config.safety.scan_recent_chats))
            self.enqueue_event("contacts", [chat.name for chat in chats])
            self.log(f"Loaded {len(chats)} chat(s).")

        self.run_in_thread(work, "Refreshing contacts")

    # ------------------------------------------------------------------
    # Contacts
    # ------------------------------------------------------------------
    def render_contact_list(self) -> None:
        needle = self.contact_filter_var.get().strip().lower()
        muted = self.runtime_state.muted_names()
        self.visible_contacts = [name for name in self.contacts if needle in name.lower()] if needle else list(self.contacts)

        self.contact_listbox.delete(0, "end")
        for name in self.visible_contacts:
            marks = []
            if name in muted:
                marks.append("muted")
            if self.profile_store.has_profile(name):
                marks.append("profile")
            if self.contact_store.has_example(name):
                marks.append("example")
            label = f"{name}   [{', '.join(marks)}]" if marks else name
            self.contact_listbox.insert("end", label)

        if not self.contacts:
            self.contact_count_var.set("No contacts loaded — press Refresh")
        elif len(self.visible_contacts) == len(self.contacts):
            self.contact_count_var.set(f"{len(self.contacts)} chat(s)")
        else:
            self.contact_count_var.set(f"{len(self.visible_contacts)} of {len(self.contacts)} chat(s)")

    def selected_contact(self) -> str:
        selection = self.contact_listbox.curselection()
        if not selection:
            return ""
        index = selection[0]
        if index >= len(self.visible_contacts):
            return ""
        return self.visible_contacts[index]

    def load_selected_contact_settings(self) -> None:
        contact = self.selected_contact()
        if not contact:
            return
        self.selected_contact_var.set(contact)
        badges = []
        if self.runtime_state.is_muted(contact):
            badges.append("Muted — no replies will be sent")
        replies = self.runtime_state.replies_in_last_hour(contact)
        if replies:
            badges.append(f"{replies} repl{'y' if replies == 1 else 'ies'} in the last hour")
        self.selected_contact_badges_var.set("  ·  ".join(badges) or "No replies sent recently")

        profile = self.profile_store.read_profile(contact)
        self.address_as_var.set(profile.address_as)
        self._set_text_widget(self.relationship_text, profile.relationship)
        self._set_text_widget(self.my_reply_style_text, profile.my_reply_style)
        self._set_text_widget(self.their_message_style_text, profile.their_message_style)
        self._set_text_widget(self.typical_topics_text, profile.typical_topics)
        self._set_text_widget(self.special_instructions_text, profile.special_instructions)
        self._set_text_widget(self.boundaries_text, profile.boundaries)
        self._set_text_widget(self.example_text, self.contact_store.read_example(contact))

    def save_contact_profile(self) -> None:
        contact = self.selected_contact()
        if not contact:
            messagebox.showwarning("Reply profile", "Select a contact first.")
            return
        profile = ContactProfile(
            address_as=self.address_as_var.get().strip(),
            relationship=self.relationship_text.get("1.0", "end").strip(),
            my_reply_style=self.my_reply_style_text.get("1.0", "end").strip(),
            their_message_style=self.their_message_style_text.get("1.0", "end").strip(),
            typical_topics=self.typical_topics_text.get("1.0", "end").strip(),
            special_instructions=self.special_instructions_text.get("1.0", "end").strip(),
            boundaries=self.boundaries_text.get("1.0", "end").strip(),
        )
        path = self.profile_store.write_profile(contact, profile)
        self.log(f"Saved reply profile for {contact}: {path}")
        self.render_contact_list()
        messagebox.showinfo("Reply profile", f"Reply profile saved for {contact}.")

    @staticmethod
    def _set_text_widget(widget: tk.Text, value: str) -> None:
        state = str(widget.cget("state"))
        widget.configure(state="normal")
        widget.delete("1.0", "end")
        widget.insert("1.0", value)
        widget.configure(state=state)

    def save_example(self) -> None:
        contact = self.selected_contact()
        if not contact:
            messagebox.showwarning("Example chat", "Select a contact first.")
            return
        path = self.contact_store.write_example(contact, self.example_text.get("1.0", "end"))
        self.log(f"Saved example chat for {contact}: {path}")
        self.render_contact_list()
        messagebox.showinfo("Example chat", f"Example chat saved for {contact}.")

    def import_example(self) -> None:
        contact = self.selected_contact()
        if not contact:
            messagebox.showwarning("Example chat", "Select a contact first.")
            return
        source = filedialog.askopenfilename(
            title="Choose example chat TXT",
            filetypes=[("Text files", "*.txt"), ("All files", "*.*")],
        )
        if not source:
            return
        try:
            path = self.contact_store.import_example_file(contact, Path(source))
        except OSError as exc:
            messagebox.showerror("Example chat", f"Could not read that file: {exc}")
            return
        self._set_text_widget(self.example_text, self.contact_store.read_example(contact))
        self.log(f"Imported example chat for {contact}: {path}")
        self.render_contact_list()

    def toggle_mute_selected(self) -> None:
        contact = self.selected_contact()
        if not contact:
            messagebox.showwarning("Mute", "Select a contact first.")
            return
        if self.runtime_state.is_muted(contact):
            self.runtime_state.unmute(contact)
            self.log(f"Unmuted {contact}.")
        else:
            self.runtime_state.mute(contact)
            self.log(f"Muted {contact}.")
        self.render_contact_list()
        self.load_selected_contact_settings()

    def check_selected_chat_type(self) -> None:
        contact = self.selected_contact()
        if not contact:
            messagebox.showwarning("Chat type", "Select a contact first.")
            return

        def work() -> None:
            with self.driver.exclusive():
                self.driver.open_chat(contact)
                snapshot = self.driver.classify_active_chat(contact)
            kind = "group" if snapshot.is_group else "individual" if snapshot.is_individual else "unknown"
            message = (
                f"Chat: {snapshot.title or contact}\n"
                f"Type: {kind}\n"
                f"Reason: {snapshot.reason}\n"
                f"Subtitle: {snapshot.subtitle or '(none)'}"
            )
            self.log(f"Chat type for {contact}: {kind} ({snapshot.reason}).")
            self.enqueue_event("messagebox", ("Chat type", message))

        self.run_in_thread(work, "Checking chat type")

    # ------------------------------------------------------------------
    # Schedule
    # ------------------------------------------------------------------
    def apply_schedule_preset(self, days: list[int], start: str, end: str) -> None:
        for index, variable in enumerate(self.day_vars):
            variable.set(index in days)
        self.start_time_var.set(start)
        self.end_time_var.set(end)
        self.schedule_enabled_var.set(True)
        self.update_schedule_preview()

    def update_schedule_preview(self) -> None:
        if not self.schedule_enabled_var.get():
            self.schedule_preview_var.set("Replies are allowed at any time.")
            return
        days = [index for index, variable in enumerate(self.day_vars) if variable.get()]
        if not days:
            self.schedule_preview_var.set("Select at least one day.")
            return
        try:
            parse_hhmm(self.start_time_var.get())
            parse_hhmm(self.end_time_var.get())
        except ValueError as exc:
            self.schedule_preview_var.set(f"Invalid time: {exc}")
            return
        names = ", ".join(DAY_NAMES[day] for day in days)
        overnight = " (overnight)" if self.start_time_var.get() > self.end_time_var.get() else ""
        self.schedule_preview_var.set(
            f"{names} from {self.start_time_var.get()} to {self.end_time_var.get()}{overnight}"
        )

    def save_schedule(self) -> None:
        start = self.start_time_var.get().strip()
        end = self.end_time_var.get().strip()
        try:
            parse_hhmm(start)
            parse_hhmm(end)
        except ValueError as exc:
            messagebox.showerror("Schedule", f"{exc}. Use 24-hour HH:MM, for example 08:30.")
            return
        days = [index for index, variable in enumerate(self.day_vars) if variable.get()]
        enabled = self.schedule_enabled_var.get()
        if enabled and not days:
            messagebox.showerror("Schedule", "Select at least one day.")
            return

        self.config.schedule.enabled = enabled
        self.config.schedule.start_time = start
        self.config.schedule.end_time = end
        self.config.schedule.days = days or list(range(7))
        save_config(self.paths.config_path, self.config)
        self.refresh_summaries()
        self.log("Schedule saved.")
        messagebox.showinfo("Schedule", "Schedule saved.")

    # ------------------------------------------------------------------
    # Settings
    # ------------------------------------------------------------------
    def save_settings(self, show_message: bool = True) -> bool:
        # Parse everything into locals first so a bad value cannot leave the
        # config half-updated.
        try:
            cooldown = int(float(self.cooldown_var.get()))
            max_hour = int(float(self.max_hour_var.get()))
            scan_recent = int(float(self.scan_recent_var.get()))
            max_incoming = int(float(self.max_incoming_var.get()))
            poll_seconds = int(float(self.poll_seconds_var.get()))
            typing_delay = float(self.typing_delay_var.get())
        except (ValueError, tk.TclError):
            messagebox.showerror("Settings", "Timing and limit fields must be numbers.")
            return False

        self.config.theme = self.theme_var.get()
        self.config.biography = self.bio_text.get("1.0", "end").strip()
        self.config.whatsapp.browser = self.browser_var.get()
        self.config.whatsapp.poll_seconds = poll_seconds

        safety = self.config.safety
        safety.auto_send = self.auto_send_var.get()
        safety.reply_to_groups = self.reply_groups_var.get()
        safety.strict_group_protection = self.strict_group_protection_var.get()
        safety.ignore_existing_on_start = self.ignore_existing_var.get()
        safety.disclose_ai = self.disclose_ai_var.get()
        safety.cooldown_seconds = cooldown
        safety.max_replies_per_chat_per_hour = max_hour
        safety.scan_recent_chats = scan_recent
        safety.max_incoming_messages = max_incoming
        safety.typing_delay_seconds = typing_delay
        safety.opt_out_keywords = _lines(self.opt_out_text)
        safety.ignored_chat_names = _lines(self.ignored_chats_text)
        safety.bot_indicator_enabled = self.bot_indicator_enabled_var.get()
        safety.bot_indicator_text = self.bot_indicator_text_var.get().strip()
        position = self.bot_indicator_position_var.get()
        safety.bot_indicator_position = position if position in ("start", "end") else "end"

        save_config(self.paths.config_path, self.config)
        self._sync_settings_vars()
        self.apply_theme()
        self.refresh_summaries()
        self.log("Settings saved.")
        if show_message:
            messagebox.showinfo("Settings", "Settings saved.")
        return True

    def _sync_settings_vars(self) -> None:
        safety = self.config.safety
        self.cooldown_var.set(str(safety.cooldown_seconds))
        self.max_hour_var.set(str(safety.max_replies_per_chat_per_hour))
        self.scan_recent_var.set(str(safety.scan_recent_chats))
        self.max_incoming_var.set(str(safety.max_incoming_messages))
        self.typing_delay_var.set(str(safety.typing_delay_seconds))
        self.poll_seconds_var.set(str(self.config.whatsapp.poll_seconds))
        self.browser_var.set(self.config.whatsapp.browser)
        self.bot_indicator_enabled_var.set(safety.bot_indicator_enabled)
        self.bot_indicator_text_var.set(safety.bot_indicator_text)
        self.bot_indicator_position_var.set(safety.bot_indicator_position)

    def open_data_folder(self) -> None:
        self._open_path(self.paths.data_dir)

    def _open_path(self, path: Path) -> None:
        try:
            if sys.platform == "win32":
                subprocess.Popen(["explorer", str(path)])
            elif sys.platform == "darwin":
                subprocess.Popen(["open", str(path)])
            else:
                subprocess.Popen(["xdg-open", str(path)])
        except OSError as exc:
            messagebox.showerror("Open folder", f"Could not open {path}: {exc}")

    # ------------------------------------------------------------------
    # Drafts
    # ------------------------------------------------------------------
    def load_selected_draft(self) -> None:
        draft = self._selected_draft(warn=False)
        self.active_draft = draft
        if not draft:
            self.draft_header_var.set("Select a pending reply to review it")
            self._set_text_widget(self.incoming_text, "")
            self._set_text_widget(self.draft_text, "")
            return
        created = time.strftime("%H:%M:%S", time.localtime(draft.created_at))
        self.draft_header_var.set(f"{draft.contact_name}  ·  drafted at {created}")
        self._set_text_widget(self.incoming_text, draft.incoming_text)
        self._set_text_widget(self.draft_text, draft.reply_text)

    def approve_selected_draft(self) -> None:
        draft = self._selected_draft()
        if not draft:
            return
        body = self.draft_text.get("1.0", "end").strip()
        if not body:
            messagebox.showwarning("Send reply", "The reply is empty. Write something or discard the draft.")
            return
        if not messagebox.askyesno("Send reply", f"Send this reply to {draft.contact_name}?"):
            return

        def work() -> None:
            self.service.send_draft(draft, text=body)
            self.enqueue_event("remove_draft", draft.fingerprint)

        self.run_in_thread(work, f"Sending to {draft.contact_name}")

    def regenerate_selected_draft(self) -> None:
        draft = self._selected_draft()
        if not draft:
            return

        def work() -> None:
            incoming = [line for line in draft.incoming_text.splitlines() if line.strip()]
            profile = self.profile_store.read_profile(draft.contact_name)
            messages = build_messages(
                PromptContext(
                    biography=self.config.biography,
                    contact_name=draft.chat_name or draft.contact_name,
                    incoming_messages=incoming,
                    recent_chat=[],
                    example_chat=self.contact_store.read_example(draft.contact_name),
                    contact_profile=profile,
                    safety=self.config.safety,
                )
            )
            reply = provider_from_config(self.config.provider).generate(messages)
            reply = strip_speaker_prefix(
                reply, speaker_names(draft.chat_name, draft.contact_name, profile)
            )
            if not reply:
                raise AIProviderError("The model returned an empty reply.")
            self.enqueue_event("update_draft", (draft.fingerprint, reply))
            self.log(f"Regenerated draft for {draft.contact_name}.")

        self.run_in_thread(work, "Regenerating reply")

    def discard_selected_draft(self) -> None:
        draft = self._selected_draft()
        if not draft:
            return
        self.service.discard_draft(draft)
        self.remove_draft(draft.fingerprint)

    def _selected_draft(self, warn: bool = True) -> ReplyDraft | None:
        selected = self.pending_tree.selection()
        if not selected:
            if warn:
                messagebox.showwarning("Pending replies", "Select a draft first.")
            return None
        return self.pending_drafts.get(selected[0])

    def add_draft(self, payload: object) -> None:
        if not isinstance(payload, ReplyDraft):
            return
        self.pending_drafts[payload.fingerprint] = payload
        if self.pending_tree.exists(payload.fingerprint):
            self.pending_tree.delete(payload.fingerprint)
        self.pending_tree.insert(
            "",
            "end",
            iid=payload.fingerprint,
            values=(
                payload.contact_name,
                time.strftime("%H:%M", time.localtime(payload.created_at)),
                _shorten(payload.reply_text, 200),
            ),
        )
        if not self.pending_tree.selection():
            self.pending_tree.selection_set(payload.fingerprint)
        self.refresh_summaries()

    def update_draft_text(self, fingerprint: str, reply: str) -> None:
        draft = self.pending_drafts.get(fingerprint)
        if not draft:
            return
        draft.reply_text = reply
        if self.pending_tree.exists(fingerprint):
            self.pending_tree.set(fingerprint, "preview", _shorten(reply, 200))
        if self.active_draft and self.active_draft.fingerprint == fingerprint:
            self._set_text_widget(self.draft_text, reply)

    def remove_draft(self, fingerprint: str) -> None:
        self.pending_drafts.pop(fingerprint, None)
        if self.pending_tree.exists(fingerprint):
            self.pending_tree.delete(fingerprint)
        if self.active_draft and self.active_draft.fingerprint == fingerprint:
            self.active_draft = None
            self.load_selected_draft()
        self.refresh_summaries()

    # ------------------------------------------------------------------
    # Summaries and logs
    # ------------------------------------------------------------------
    def refresh_summaries(self) -> None:
        self.schedule_summary_var.set(describe_schedule(self.config.schedule))
        self.update_schedule_preview()
        mode = "Auto-send is ON" if self.auto_send_var.get() else "Approval mode — you confirm every reply"
        self.mode_var.set(mode)
        self.counters_var.set(
            f"Pending: {len(self.pending_drafts)}   ·   Contacts: {len(self.contacts)}   ·   "
            f"{'Auto-send' if self.auto_send_var.get() else 'Approval'}"
        )

    def clear_logs(self) -> None:
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.configure(state="disabled")

    def copy_logs(self) -> None:
        text = self.log_text.get("1.0", "end").strip()
        if not text:
            return
        self.root.clipboard_clear()
        self.root.clipboard_append(text)
        self.footer_var.set("Log copied to the clipboard")

    def open_log_folder(self) -> None:
        self._open_path(self.paths.logs_dir)

    def log(self, message: str) -> None:
        self.enqueue_event("log", message)

    def _append_log(self, message: str) -> None:
        timestamp = time.strftime("%H:%M:%S")
        line = f"[{timestamp}] {message}"
        try:
            log_path = self.paths.logs_dir / "app.log"
            log_path.parent.mkdir(parents=True, exist_ok=True)
            with log_path.open("a", encoding="utf-8") as handle:
                handle.write(line + "\n")
        except OSError:
            pass

        self.log_text.configure(state="normal")
        self.log_text.insert("end", line + "\n")
        # Keep the widget bounded; the full history stays in app.log.
        line_count = int(self.log_text.index("end-1c").split(".")[0])
        if line_count > MAX_LOG_LINES:
            self.log_text.delete("1.0", f"{line_count - MAX_LOG_LINES}.0")
        if self.autoscroll_var.get():
            self.log_text.see("end")
        self.log_text.configure(state="disabled")
        self.footer_var.set(message[:160])

    # ------------------------------------------------------------------
    # Event loop
    # ------------------------------------------------------------------
    def enqueue_event(self, event_type: str, payload: object) -> None:
        self.event_queue.put((event_type, payload))

    def process_events(self) -> None:
        while True:
            try:
                event_type, payload = self.event_queue.get_nowait()
            except queue.Empty:
                break
            try:
                self._handle_event(event_type, payload)
            except Exception as exc:  # never let one bad event kill the loop
                self._append_log(f"UI event '{event_type}' failed: {short_error(exc)}")
        self.root.after(150, self.process_events)

    def _handle_event(self, event_type: str, payload: object) -> None:
        if event_type == "log":
            self._append_log(str(payload))
        elif event_type == "draft":
            self.add_draft(payload)
        elif event_type == "update_draft":
            fingerprint, reply = payload
            self.update_draft_text(str(fingerprint), str(reply))
        elif event_type == "remove_draft":
            self.remove_draft(str(payload))
        elif event_type == "models":
            models = [str(item) for item in payload]
            self.model_combo.configure(values=models)
            if models and not self.model_var.get():
                self.model_var.set(models[0])
        elif event_type == "contacts":
            self.contacts = [str(item) for item in payload]
            self.render_contact_list()
            self.refresh_summaries()
        elif event_type == "status":
            self.status_var.set(str(payload))
            self.update_status_pill()
        elif event_type == "connection":
            self.connection_var.set(str(payload))
        elif event_type == "busy":
            self._set_busy(int(payload))
        elif event_type == "messagebox":
            title, message = payload
            messagebox.showinfo(str(title), str(message))
        elif event_type == "errorbox":
            title, message = payload
            messagebox.showerror(str(title), str(message))

    def _set_busy(self, delta: int) -> None:
        self._busy_count = max(0, self._busy_count + delta)
        if self._busy_count:
            self.busy_bar.grid()
            self.busy_bar.start(12)
        else:
            self.busy_bar.stop()
            self.busy_bar.grid_remove()

    def run_in_thread(self, func, label: str = "") -> None:
        if label:
            self.footer_var.set(f"{label}...")
        self.enqueue_event("busy", 1)

        def guarded() -> None:
            try:
                func()
            except Exception as exc:
                message = short_error(exc)
                self.log(f"{label or 'Background task'} failed: {message}")
                self.enqueue_event("errorbox", (label or "Action failed", message))
            finally:
                self.enqueue_event("busy", -1)

        threading.Thread(target=guarded, daemon=True).start()

    def on_close(self) -> None:
        if self.service.is_running and not messagebox.askyesno(
            "Quit", "The auto replier is still running. Stop it and quit?"
        ):
            return
        if self.service.is_running:
            self.service.stop()
        self.root.destroy()
        # Closing the browser can block, so do it after the window is gone.
        try:
            self.driver.close()
        except Exception:
            pass


def _lines(widget: tk.Text) -> list[str]:
    return [line.strip() for line in widget.get("1.0", "end").splitlines() if line.strip()]


def _shorten(value: str, limit: int) -> str:
    value = " ".join(value.split())
    if len(value) <= limit:
        return value
    return value[: limit - 1] + "…"


def _time_choices() -> list[str]:
    return [f"{hour:02d}:{minute:02d}" for hour in range(24) for minute in (0, 30)]


def main() -> None:
    AutoReplyApp().run()
