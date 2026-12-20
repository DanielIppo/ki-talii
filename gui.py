import os
import sys

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import re
import yaml
import calendar
import threading
import queue
from datetime import datetime, date, timedelta, time
from typing import Dict, Any, List, Optional
import tkinter as tk
from tkinter import messagebox, filedialog
import customtkinter as ctk
from PIL import Image

from kimai_client import KimaiClient
from aw_client import ActivityWatcherClient
from merger import EventClassifier, IntervalMerger, ClassifiedEvent, TimesheetBlock
from config_loader import load_config
from settings_manager import (
    load_settings,
    save_settings,
    check_activitywatcher_online,
    open_activitywatcher_download_page,
    export_kimai_projects_to_file
)
from llm_assistant import (
    OllamaProvider,
    AiAnalysisResult,
    AiSuggestion,
    analyze_period_with_llm
)

APP_VERSION = "1.5.2"

WEEKDAY_SHORT_IT = ["Lun", "Mar", "Mer", "Gio", "Ven", "Sab", "Dom"]
WEEKDAY_FULL_IT = ["Lunedì", "Martedì", "Mercoledì", "Giovedì", "Venerdì", "Sabato", "Domenica"]
MONTH_NAMES_IT = [
    "", "Gennaio", "Febbraio", "Marzo", "Aprile", "Maggio", "Giugno",
    "Luglio", "Agosto", "Settembre", "Ottobre", "Novembre", "Dicembre"
]


def get_period_dates(
    mode: str,
    ref_date: date,
    custom_start: Optional[date] = None,
    custom_end: Optional[date] = None
) -> List[date]:
    if mode == "week":
        monday = ref_date - timedelta(days=ref_date.weekday())
        return [monday + timedelta(days=i) for i in range(7)]
    if mode == "month":
        if custom_start is not None and custom_end is not None and custom_end >= custom_start:
            total_days = (custom_end - custom_start).days + 1
            return [custom_start + timedelta(days=i) for i in range(total_days)]
        days_in_month = calendar.monthrange(ref_date.year, ref_date.month)[1]
        return [date(ref_date.year, ref_date.month, d) for d in range(1, days_in_month + 1)]
    return [ref_date]


def format_period_label(
    mode: str,
    ref_date: date,
    custom_start: Optional[date] = None,
    custom_end: Optional[date] = None
) -> str:
    if mode == "week":
        days = get_period_dates("week", ref_date)
        return f"{days[0].strftime('%d/%m')} - {days[-1].strftime('%d/%m/%Y')}"
    if mode == "month":
        if custom_start is not None and custom_end is not None and custom_end >= custom_start:
            return f"{custom_start.strftime('%d/%m/%Y')} - {custom_end.strftime('%d/%m/%Y')}"
        return f"{MONTH_NAMES_IT[ref_date.month]} {ref_date.year}"
    return ref_date.strftime("%Y-%m-%d")


def get_resource_path(relative_path: str) -> str:
    """
    Restituisce il percorso assoluto di una risorsa, compatibile con PyInstaller e dev locale.
    """
    if getattr(sys, 'frozen', False):
        base_dir = getattr(sys, '_MEIPASS', os.path.dirname(sys.executable))
    else:
        base_dir = os.path.dirname(os.path.abspath(__file__))

    path = os.path.join(base_dir, relative_path)
    if os.path.exists(path):
        return path

    alt_path = os.path.join(os.path.dirname(sys.executable), relative_path)
    if os.path.exists(alt_path):
        return alt_path
    return path


def format_duration(seconds: float) -> str:
    m, s = divmod(int(seconds), 60)
    h, m = divmod(m, 60)
    if h > 0:
        return f"{h}h {m:02d}m"
    return f"{m}m {s:02d}s"


class ModernCalendarDialog(ctk.CTkToplevel):
    """Mini calendario popup in CustomTkinter."""
    def __init__(self, parent, current_date: date, on_select):
        super().__init__(parent)
        self.title("Seleziona data")
        self.geometry("340x360")
        self.resizable(False, False)
        self.transient(parent)
        self.grab_set()

        self.on_select = on_select
        self.year = current_date.year
        self.month = current_date.month
        self.selected_date = current_date

        self._build_ui()

    def _build_ui(self):
        nav_frame = ctk.CTkFrame(self, fg_color="transparent")
        nav_frame.pack(fill="x", padx=15, pady=(15, 10))

        btn_prev = ctk.CTkButton(nav_frame, text="◀", width=35, height=30, command=self._prev_month)
        btn_prev.pack(side="left")

        self.lbl_month_year = ctk.CTkLabel(nav_frame, text="", font=ctk.CTkFont(size=14, weight="bold"))
        self.lbl_month_year.pack(side="left", expand=True)

        btn_next = ctk.CTkButton(nav_frame, text="▶", width=35, height=30, command=self._next_month)
        btn_next.pack(side="right")

        self.grid_frame = ctk.CTkFrame(self, fg_color="transparent")
        self.grid_frame.pack(padx=15, pady=5)

        self._render_days()

    def _render_days(self):
        for widget in self.grid_frame.winfo_children():
            widget.destroy()

        month_names = [
            "", "Gennaio", "Febbraio", "Marzo", "Aprile", "Maggio", "Giugno",
            "Luglio", "Agosto", "Settembre", "Ottobre", "Novembre", "Dicembre"
        ]
        self.lbl_month_year.configure(text=f"{month_names[self.month]} {self.year}")

        days_header = ["Lu", "Ma", "Me", "Gi", "Ve", "Sa", "Do"]
        for col, h in enumerate(days_header):
            lbl = ctk.CTkLabel(
                self.grid_frame,
                text=h,
                width=38,
                font=ctk.CTkFont(size=11, weight="bold"),
                text_color=("gray30", "gray70")
            )
            lbl.grid(row=0, column=col, pady=2)

        cal = calendar.Calendar(firstweekday=0)
        month_days = cal.monthdayscalendar(self.year, self.month)
        today = date.today()

        for r_idx, week in enumerate(month_days):
            for c_idx, day in enumerate(week):
                if day == 0:
                    continue
                d_obj = date(self.year, self.month, day)
                is_selected = (d_obj == self.selected_date)
                is_today = (d_obj == today)

                btn_color = ("#1f538d", "#1f538d") if is_selected else ("#e1e9f5", "#2a2d32")
                text_color = "white" if is_selected else ("#1a73e8" if is_today else ("gray10", "gray90"))

                btn = ctk.CTkButton(
                    self.grid_frame,
                    text=str(day),
                    width=38,
                    height=32,
                    corner_radius=6,
                    fg_color=btn_color,
                    text_color=text_color,
                    hover_color=("#1668c1", "#3a3d45"),
                    font=ctk.CTkFont(size=11, weight="bold" if is_selected or is_today else "normal"),
                    command=lambda d=d_obj: self._choose(d)
                )
                btn.grid(row=r_idx + 1, column=c_idx, padx=2, pady=2)

    def _prev_month(self):
        if self.month == 1:
            self.month = 12
            self.year -= 1
        else:
            self.month -= 1
        self._render_days()

    def _next_month(self):
        if self.month == 12:
            self.month = 1
            self.year += 1
        else:
            self.month += 1
        self._render_days()

    def _choose(self, chosen_date: date):
        self.on_select(chosen_date)
        self.destroy()


class SettingsDialog(ctk.CTkToplevel):
    """Finestra Impostazioni: configurazione credenziali Kimai, file regole e export progetti."""
    def __init__(self, parent, on_save_callback):
        super().__init__(parent)
        self.title(f"Impostazioni - ki-talii v{APP_VERSION}")
        self.geometry("640x660")
        self.resizable(False, False)
        self.transient(parent)
        self.grab_set()

        ico_file = get_resource_path(os.path.join("assets", "icon.ico"))
        png_file = get_resource_path(os.path.join("assets", "icon.png"))
        try:
            if sys.platform.startswith('win') and os.path.exists(ico_file):
                self.iconbitmap(ico_file)
            elif os.path.exists(png_file):
                img = tk.PhotoImage(file=png_file)
                self.iconphoto(False, img)
        except Exception:
            pass

        self.on_save_callback = on_save_callback
        self.settings = load_settings()

        self._build_ui()

    def _build_ui(self):
        # Titolo
        lbl_title = ctk.CTkLabel(
            self,
            text="⚙️ Impostazioni ki-talii",
            font=ctk.CTkFont(size=18, weight="bold")
        )
        lbl_title.pack(anchor="w", padx=25, pady=(20, 15))

        scroll = ctk.CTkScrollableFrame(self, corner_radius=10)
        scroll.pack(fill="both", expand=True, padx=20, pady=(0, 15))

        # --- SEZIONE 1: KIMAI ---
        sec_kimai = ctk.CTkFrame(scroll, corner_radius=8)
        sec_kimai.pack(fill="x", padx=5, pady=8)

        ctk.CTkLabel(
            sec_kimai,
            text="CONNESSIONE KIMAI",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color=("gray40", "gray60")
        ).pack(anchor="w", padx=15, pady=(12, 6))

        # URL
        ctk.CTkLabel(sec_kimai, text="URL Server Kimai (con /api finale):").pack(anchor="w", padx=15, pady=(4, 0))
        self.entry_kimai_url = ctk.CTkEntry(sec_kimai, placeholder_text="es. https://tt.miodominio.it/api")
        self.entry_kimai_url.insert(0, self.settings.get("kimai_url", ""))
        self.entry_kimai_url.pack(fill="x", padx=15, pady=(2, 8))

        # Username
        ctk.CTkLabel(sec_kimai, text="Nome Utente Kimai:").pack(anchor="w", padx=15, pady=(4, 0))
        self.entry_kimai_user = ctk.CTkEntry(sec_kimai, placeholder_text="es. nome.cognome")
        self.entry_kimai_user.insert(0, self.settings.get("kimai_username", ""))
        self.entry_kimai_user.pack(fill="x", padx=15, pady=(2, 8))

        # API Token
        ctk.CTkLabel(sec_kimai, text="API Token (dal Profilo utente Kimai):").pack(anchor="w", padx=15, pady=(4, 0))
        token_frame = ctk.CTkFrame(sec_kimai, fg_color="transparent")
        token_frame.pack(fill="x", padx=15, pady=(2, 8))

        self.entry_kimai_token = ctk.CTkEntry(token_frame, show="•", placeholder_text="Token API segreto")
        self.entry_kimai_token.insert(0, self.settings.get("kimai_token", ""))
        self.entry_kimai_token.pack(side="left", fill="x", expand=True, padx=(0, 6))

        self.btn_show_token = ctk.CTkButton(
            token_frame,
            text="👁️",
            width=36,
            fg_color=("gray80", "gray30"),
            text_color=("black", "white"),
            command=self._toggle_token_visibility
        )
        self.btn_show_token.pack(side="right")

        # Test Connessione
        test_frame = ctk.CTkFrame(sec_kimai, fg_color="transparent")
        test_frame.pack(fill="x", padx=15, pady=(4, 12))

        self.btn_test_kimai = ctk.CTkButton(
            test_frame,
            text="🧪 Verifica Connessione Kimai",
            width=190,
            command=self._test_kimai_connection
        )
        self.btn_test_kimai.pack(side="left")

        self.lbl_kimai_test_res = ctk.CTkLabel(test_frame, text="", font=ctk.CTkFont(size=11, slant="italic"))
        self.lbl_kimai_test_res.pack(side="left", padx=12)

        # --- SEZIONE 2: FILE REGOLE PROGETTI (YAML) ---
        sec_rules = ctk.CTkFrame(scroll, corner_radius=8)
        sec_rules.pack(fill="x", padx=5, pady=8)

        ctk.CTkLabel(
            sec_rules,
            text="REGOLE DI MATCHING (config.yaml)",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color=("gray40", "gray60")
        ).pack(anchor="w", padx=15, pady=(12, 6))

        ctk.CTkLabel(
            sec_rules,
            text="Seleziona il file YAML dal tuo computer contenente le associazioni:",
            text_color=("gray30", "gray70")
        ).pack(anchor="w", padx=15, pady=(2, 4))

        rules_sel_frame = ctk.CTkFrame(sec_rules, fg_color="transparent")
        rules_sel_frame.pack(fill="x", padx=15, pady=(2, 12))

        self.entry_rules_file = ctk.CTkEntry(rules_sel_frame)
        self.entry_rules_file.insert(0, self.settings.get("rules_file", ""))
        self.entry_rules_file.pack(side="left", fill="x", expand=True, padx=(0, 8))

        btn_browse_rules = ctk.CTkButton(
            rules_sel_frame,
            text="📂 Sfoglia...",
            width=90,
            command=self._browse_rules_file
        )
        btn_browse_rules.pack(side="right")

        # --- SEZIONE 3: GENERATORE ELENCO PROGETTI KIMAI ---
        sec_export = ctk.CTkFrame(scroll, corner_radius=8)
        sec_export.pack(fill="x", padx=5, pady=8)

        ctk.CTkLabel(
            sec_export,
            text="GENERATORE DI RIFERIMENTO PROGETTI",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color=("gray40", "gray60")
        ).pack(anchor="w", padx=15, pady=(12, 4))

        ctk.CTkLabel(
            sec_export,
            text="Scarica direttamente dal tuo Kimai tutti i clienti, progetti e ID attività,\n"
                 "salvandoli in un file di testo per aiutarti a compilare le regole YAML.",
            text_color=("gray30", "gray70"),
            justify="left"
        ).pack(anchor="w", padx=15, pady=(2, 8))

        btn_export = ctk.CTkButton(
            sec_export,
            text="📄 Genera file elenco progetti Kimai",
            fg_color=("#1f6aa5", "#1f6aa5"),
            height=36,
            command=self._export_kimai_projects
        )
        btn_export.pack(anchor="w", padx=15, pady=(0, 14))

        # --- SEZIONE 4: ACTIVITYWATCHER ---
        sec_aw = ctk.CTkFrame(scroll, corner_radius=8)
        sec_aw.pack(fill="x", padx=5, pady=8)

        ctk.CTkLabel(
            sec_aw,
            text="ACTIVITYWATCHER",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color=("gray40", "gray60")
        ).pack(anchor="w", padx=15, pady=(12, 6))

        ctk.CTkLabel(sec_aw, text="URL Server locale ActivityWatcher:").pack(anchor="w", padx=15, pady=(2, 0))
        self.entry_aw_url = ctk.CTkEntry(sec_aw)
        self.entry_aw_url.insert(0, self.settings.get("aw_url", "http://localhost:5600/api/0"))
        self.entry_aw_url.pack(fill="x", padx=15, pady=(2, 12))

        # --- SEZIONE 5: ASSISTENTE AI LOCALE (OLLAMA - OPZIONALE) ---
        sec_ai = ctk.CTkFrame(scroll, corner_radius=8)
        sec_ai.pack(fill="x", padx=5, pady=8)

        ctk.CTkLabel(
            sec_ai,
            text="ASSISTENTE AI LOCALE (OLLAMA - OPZIONALE)",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color=("gray40", "gray60")
        ).pack(anchor="w", padx=15, pady=(12, 4))

        ctk.CTkLabel(
            sec_ai,
            text="Analizza il periodo rispetto al trend storico su Kimai e propone aggiustamenti\n"
                 "che verranno applicati solo dopo la tua conferma esplicita.",
            text_color=("gray30", "gray70"),
            justify="left"
        ).pack(anchor="w", padx=15, pady=(0, 8))

        self.var_llm_enabled = tk.BooleanVar(value=bool(self.settings.get("llm_enabled", False)))
        self.switch_llm_enabled = ctk.CTkSwitch(
            sec_ai,
            text="Abilita analisi AI locale (Ollama)",
            variable=self.var_llm_enabled,
            font=ctk.CTkFont(size=12, weight="bold")
        )
        self.switch_llm_enabled.pack(anchor="w", padx=15, pady=(2, 10))

        ctk.CTkLabel(sec_ai, text="URL Server locale Ollama:").pack(anchor="w", padx=15, pady=(2, 0))
        self.entry_llm_url = ctk.CTkEntry(sec_ai, placeholder_text="http://localhost:11434")
        self.entry_llm_url.insert(0, self.settings.get("llm_base_url", "http://localhost:11434"))
        self.entry_llm_url.pack(fill="x", padx=15, pady=(2, 8))

        ai_row = ctk.CTkFrame(sec_ai, fg_color="transparent")
        ai_row.pack(fill="x", padx=15, pady=(2, 8))

        ai_col_model = ctk.CTkFrame(ai_row, fg_color="transparent")
        ai_col_model.pack(side="left", fill="x", expand=True, padx=(0, 8))
        ctk.CTkLabel(ai_col_model, text="Modello Ollama (consigliato: gemma4:e4b):").pack(anchor="w")
        current_model = str(self.settings.get("llm_model", "gemma4:e4b")).strip() or "gemma4:e4b"
        model_values = [current_model]
        for preset in ("gemma4:e4b", "gemma4:e2b"):
            if preset not in model_values:
                model_values.append(preset)
        self.combo_llm_model = ctk.CTkComboBox(ai_col_model, values=model_values)
        self.combo_llm_model.set(current_model)
        self.combo_llm_model.pack(fill="x", pady=(2, 0))

        ai_col_ctx = ctk.CTkFrame(ai_row, fg_color="transparent", width=130)
        ai_col_ctx.pack(side="left")
        ctk.CTkLabel(ai_col_ctx, text="Contesto (num_ctx):").pack(anchor="w")
        self.entry_llm_ctx = ctk.CTkEntry(ai_col_ctx, width=130, justify="center")
        self.entry_llm_ctx.insert(0, str(self.settings.get("llm_num_ctx", 4096)))
        self.entry_llm_ctx.pack(pady=(2, 0))

        ai_test_frame = ctk.CTkFrame(sec_ai, fg_color="transparent")
        ai_test_frame.pack(fill="x", padx=15, pady=(4, 12))

        self.btn_test_ollama = ctk.CTkButton(
            ai_test_frame,
            text="🧪 Verifica Ollama",
            width=155,
            command=self._test_ollama_connection
        )
        self.btn_test_ollama.pack(side="left")

        self.lbl_ollama_test_res = ctk.CTkLabel(
            ai_test_frame,
            text="",
            font=ctk.CTkFont(size=11, slant="italic"),
            wraplength=360,
            justify="left"
        )
        self.lbl_ollama_test_res.pack(side="left", padx=12)

        # Bottom buttons
        bottom_frame = ctk.CTkFrame(self, fg_color="transparent")
        bottom_frame.pack(fill="x", padx=25, pady=(5, 20))

        btn_cancel = ctk.CTkButton(
            bottom_frame,
            text="Annulla",
            width=90,
            fg_color=("gray75", "gray30"),
            text_color=("black", "white"),
            command=self.destroy
        )
        btn_cancel.pack(side="left")

        btn_save = ctk.CTkButton(
            bottom_frame,
            text="💾 Salva & Applica",
            width=140,
            fg_color="#107c41",
            hover_color="#0e6b38",
            font=ctk.CTkFont(weight="bold"),
            command=self._save
        )
        btn_save.pack(side="right")

    def _toggle_token_visibility(self):
        if self.entry_kimai_token.cget("show") == "•":
            self.entry_kimai_token.configure(show="")
        else:
            self.entry_kimai_token.configure(show="•")

    def _browse_rules_file(self):
        chosen = filedialog.askopenfilename(
            parent=self,
            title="Seleziona file di configurazione regole",
            filetypes=[("File YAML", "*.yaml *.yml"), ("Tutti i file", "*.*")]
        )
        if chosen:
            self.entry_rules_file.delete(0, "end")
            self.entry_rules_file.insert(0, chosen)

    def _test_kimai_connection(self):
        url = self.entry_kimai_url.get().strip()
        user = self.entry_kimai_user.get().strip()
        token = self.entry_kimai_token.get().strip()

        self.lbl_kimai_test_res.configure(text="Verifica in corso...", text_color="gray60")
        self.btn_test_kimai.configure(state="disabled")

        def test_worker():
            try:
                client = KimaiClient(base_url=url, token=token, username=user)
                v = client.test_connection()
                version = v.get("version", "OK")
                self.after(0, lambda: self.lbl_kimai_test_res.configure(
                    text=f"✓ Connesso (Kimai {version})", text_color="#16a34a"
                ))
            except Exception as e:
                self.after(0, lambda: self.lbl_kimai_test_res.configure(
                    text=f"✗ Errore: {e}", text_color="#dc2626"
                ))
            finally:
                self.after(0, lambda: self.btn_test_kimai.configure(state="normal"))

        threading.Thread(target=test_worker, daemon=True).start()

    def _export_kimai_projects(self):
        url = self.entry_kimai_url.get().strip()
        user = self.entry_kimai_user.get().strip()
        token = self.entry_kimai_token.get().strip()

        save_path = filedialog.asksaveasfilename(
            parent=self,
            title="Salva elenco progetti Kimai",
            defaultextension=".txt",
            initialfile="progetti_kimai.txt",
            filetypes=[("File di testo", "*.txt"), ("Tutti i file", "*.*")]
        )
        if not save_path:
            return

        try:
            total = export_kimai_projects_to_file(url, token, user, save_path)
            messagebox.showinfo(
                "Esportazione riuscita",
                f"✓ File generato con successo!\n\n"
                f"Trovati {total} progetti salvati in:\n{save_path}"
            )
        except Exception as e:
            messagebox.showerror("Errore Esportazione", f"Impossibile esportare i progetti:\n{e}")

    def _test_ollama_connection(self):
        url = self.entry_llm_url.get().strip() or "http://localhost:11434"
        model = self.combo_llm_model.get().strip() or "gemma4:e4b"
        raw_ctx = self.entry_llm_ctx.get().strip()
        try:
            num_ctx = max(1024, int(raw_ctx))
        except ValueError:
            num_ctx = 4096

        self.lbl_ollama_test_res.configure(text="Verifica Ollama in corso...", text_color="gray60")
        self.btn_test_ollama.configure(state="disabled")

        def worker():
            provider = OllamaProvider(base_url=url, model=model, num_ctx=num_ctx)
            ok, msg, models = provider.test_connection()

            def apply_ui():
                if models:
                    merged = list(models)
                    for preset in (model, "gemma4:e4b", "gemma4:e2b"):
                        if preset and preset not in merged:
                            merged.append(preset)
                    self.combo_llm_model.configure(values=merged)
                    self.combo_llm_model.set(model)
                self.lbl_ollama_test_res.configure(
                    text=("✓ " if ok else "✗ ") + msg,
                    text_color="#16a34a" if ok else "#dc2626"
                )
                self.btn_test_ollama.configure(state="normal")

            self.after(0, apply_ui)

        threading.Thread(target=worker, daemon=True).start()

    def _save(self):
        raw_ctx = self.entry_llm_ctx.get().strip()
        try:
            llm_num_ctx = max(1024, int(raw_ctx))
        except ValueError:
            messagebox.showerror(
                "Errore Impostazioni",
                "Il campo 'Contesto (num_ctx)' deve essere un numero intero (es. 4096).",
                parent=self
            )
            return

        new_settings = {
            "kimai_url": self.entry_kimai_url.get().strip(),
            "kimai_username": self.entry_kimai_user.get().strip(),
            "kimai_token": self.entry_kimai_token.get().strip(),
            "rules_file": self.entry_rules_file.get().strip(),
            "aw_url": self.entry_aw_url.get().strip(),
            "theme": self.settings.get("theme", "dark"),
            "llm_enabled": bool(self.var_llm_enabled.get()),
            "llm_base_url": self.entry_llm_url.get().strip() or "http://localhost:11434",
            "llm_model": self.combo_llm_model.get().strip() or "gemma4:e4b",
            "llm_num_ctx": llm_num_ctx
        }
        save_settings(new_settings)
        self.on_save_callback(new_settings)
        self.destroy()


class AiReviewDialog(ctk.CTkToplevel):
    def __init__(
        self,
        parent: "ModernAwToKimaiApp",
        result: AiAnalysisResult,
        period_label: str,
        model_name: str,
        on_apply
    ):
        super().__init__(parent)
        self.result = result
        self.on_apply = on_apply
        self.check_vars: Dict[str, tk.BooleanVar] = {}

        self.title(f"Analisi AI — {period_label}")
        self.geometry("1040x700")
        self.minsize(860, 520)
        self.transient(parent)
        self.grab_set()

        self._build_ui(period_label, model_name)

        self.update_idletasks()
        px = parent.winfo_rootx() + (parent.winfo_width() - self.winfo_width()) // 2
        py = parent.winfo_rooty() + (parent.winfo_height() - self.winfo_height()) // 2
        self.geometry(f"+{max(0, px)}+{max(0, py)}")

    def _build_ui(self, period_label: str, model_name: str):
        header = ctk.CTkFrame(self, corner_radius=0, height=54)
        header.pack(fill="x", side="top")

        ctk.CTkLabel(
            header,
            text=f"✨ Analisi AI Locale ({model_name}) — {period_label}",
            font=ctk.CTkFont(size=16, weight="bold")
        ).pack(side="left", padx=20, pady=12)

        stats_card = ctk.CTkFrame(self, corner_radius=10)
        stats_card.pack(fill="x", padx=20, pady=(12, 8))

        baseline_range_str = f"{self.result.baseline_start.strftime('%d/%m/%Y')} - {self.result.baseline_end.strftime('%d/%m/%Y')}"
        if self.result.baseline_active_days > 0:
            avg_daily = self.result.baseline_total_hours / self.result.baseline_active_days
            meta_text = (
                f"Periodo analizzato: {self.result.period_total_hours:.2f}h   |   "
                f"Baseline Kimai ({baseline_range_str}): {self.result.baseline_total_hours:.2f}h "
                f"su {self.result.baseline_active_days} giorni (media {avg_daily:.2f}h/g)"
            )
        else:
            meta_text = (
                f"Periodo analizzato: {self.result.period_total_hours:.2f}h   |   "
                f"Baseline Kimai ({baseline_range_str}): nessun dato storico trovato"
            )

        ctk.CTkLabel(
            stats_card,
            text=meta_text,
            font=ctk.CTkFont(size=11, weight="bold"),
            text_color=("gray30", "gray70")
        ).pack(anchor="w", padx=15, pady=(10, 4))

        ctk.CTkLabel(
            stats_card,
            text=self.result.summary,
            font=ctk.CTkFont(size=12),
            wraplength=960,
            justify="left"
        ).pack(anchor="w", padx=15, pady=(0, 10))

        toolbar = ctk.CTkFrame(self, fg_color="transparent", height=34)
        toolbar.pack(fill="x", padx=20, pady=(4, 4))

        ctk.CTkLabel(
            toolbar,
            text=f"Proposte di aggiustamento ({len(self.result.suggestions)})",
            font=ctk.CTkFont(size=13, weight="bold")
        ).pack(side="left")

        if self.result.discarded_count > 0:
            ctk.CTkLabel(
                toolbar,
                text=f"({self.result.discarded_count} proposte non valide scartate automaticamente)",
                font=ctk.CTkFont(size=11, slant="italic"),
                text_color=("gray45", "gray60")
            ).pack(side="left", padx=10)

        if self.result.suggestions:
            ctk.CTkButton(
                toolbar,
                text="Deseleziona tutte",
                width=125,
                height=28,
                fg_color=("gray82", "gray28"),
                text_color=("gray10", "gray90"),
                hover_color=("gray75", "gray36"),
                command=lambda: self._set_all(False)
            ).pack(side="right", padx=(6, 0))

            ctk.CTkButton(
                toolbar,
                text="Seleziona tutte",
                width=115,
                height=28,
                fg_color=("gray82", "gray28"),
                text_color=("gray10", "gray90"),
                hover_color=("gray75", "gray36"),
                command=lambda: self._set_all(True)
            ).pack(side="right")

        scroll = ctk.CTkScrollableFrame(self, corner_radius=10)
        scroll.pack(fill="both", expand=True, padx=20, pady=(4, 10))

        action_styles = {
            "update_time": ("ORARIO", ("#dbeafe", "#1e3a8a"), ("#1e40af", "#93c5fd")),
            "change_project_activity": ("PROGETTO/ATT.", ("#ede9fe", "#4c1d95"), ("#5b21b6", "#ddd6fe")),
            "merge_blocks": ("UNISCI", ("#fef3c7", "#78350f"), ("#92400e", "#fde68a")),
            "delete_block": ("ELIMINA", ("#fee2e2", "#7f1d1d"), ("#b91c1c", "#fecaca")),
        }

        if not self.result.suggestions:
            ctk.CTkLabel(
                scroll,
                text="Nessuna correzione suggerita: gli intervalli risultano coerenti col trend.",
                font=ctk.CTkFont(size=13, slant="italic"),
                text_color=("#16a34a", "#4ade80")
            ).pack(pady=40)
        else:
            for s in self.result.suggestions:
                var = tk.BooleanVar(value=(s.confidence == "alta"))
                self.check_vars[s.suggestion_id] = var

                card = ctk.CTkFrame(scroll, corner_radius=8, fg_color=("gray92", "#23272d"))
                card.pack(fill="x", pady=4, padx=2)

                top_row = ctk.CTkFrame(card, fg_color="transparent")
                top_row.pack(fill="x", padx=10, pady=(8, 2))

                ctk.CTkCheckBox(top_row, text="", width=28, variable=var).pack(side="left", padx=(0, 6))

                label_txt, bg_col, fg_col = action_styles.get(
                    s.action, (s.action.upper(), ("gray80", "#3a3f4a"), ("gray10", "gray90"))
                )
                ctk.CTkLabel(
                    top_row,
                    text=label_txt,
                    width=105,
                    font=ctk.CTkFont(size=10, weight="bold"),
                    fg_color=bg_col,
                    text_color=fg_col,
                    corner_radius=6
                ).pack(side="left", padx=(0, 8))

                ctk.CTkLabel(
                    top_row,
                    text=f"{WEEKDAY_SHORT_IT[s.target_date.weekday()]} {s.target_date.strftime('%d/%m/%Y')}",
                    font=ctk.CTkFont(size=11, weight="bold")
                ).pack(side="left", padx=(0, 10))

                conf_color = "#16a34a" if s.confidence == "alta" else ("#d97706" if s.confidence == "media" else "gray55")
                ctk.CTkLabel(
                    top_row,
                    text=f"Confidenza: {s.confidence}",
                    font=ctk.CTkFont(size=10, weight="bold"),
                    text_color=conf_color
                ).pack(side="right", padx=6)

                ctk.CTkLabel(
                    card,
                    text=f"Prima: {s.raw_before_summary}",
                    font=ctk.CTkFont(size=11),
                    text_color=("gray40", "gray60"),
                    wraplength=920,
                    justify="left"
                ).pack(anchor="w", padx=44, pady=(1, 0))

                ctk.CTkLabel(
                    card,
                    text=f"Dopo:  {s.raw_after_summary}",
                    font=ctk.CTkFont(size=11, weight="bold"),
                    wraplength=920,
                    justify="left"
                ).pack(anchor="w", padx=44, pady=(1, 2))

                ctk.CTkLabel(
                    card,
                    text=f"Motivo: {s.reason}",
                    font=ctk.CTkFont(size=11, slant="italic"),
                    text_color=("gray30", "gray70"),
                    wraplength=920,
                    justify="left"
                ).pack(anchor="w", padx=44, pady=(0, 8))

        bottom = ctk.CTkFrame(self, corner_radius=0, height=58)
        bottom.pack(fill="x", side="bottom")

        ctk.CTkLabel(
            bottom,
            text="Le modifiche selezionate vengono applicate solo in anteprima: potrai revisionarle prima dell'invio a Kimai.",
            font=ctk.CTkFont(size=11, slant="italic"),
            text_color=("gray40", "gray65")
        ).pack(side="left", padx=20)

        ctk.CTkButton(
            bottom,
            text="Chiudi senza modifiche",
            width=165,
            height=34,
            fg_color=("gray78", "gray30"),
            text_color=("gray10", "gray90"),
            hover_color=("gray70", "gray40"),
            command=self.destroy
        ).pack(side="right", padx=(8, 20), pady=12)

        if self.result.suggestions:
            ctk.CTkButton(
                bottom,
                text="Applica selezionate",
                width=165,
                height=34,
                fg_color="#107c41",
                hover_color="#0e6b38",
                font=ctk.CTkFont(size=12, weight="bold"),
                command=self._apply_selected
            ).pack(side="right", pady=12)

    def _set_all(self, value: bool):
        for var in self.check_vars.values():
            var.set(value)

    def _apply_selected(self):
        selected = [s for s in self.result.suggestions if self.check_vars.get(s.suggestion_id) and self.check_vars[s.suggestion_id].get()]
        if not selected:
            messagebox.showinfo(
                "Nessuna proposta selezionata",
                "Seleziona almeno una proposta da applicare oppure chiudi la finestra.",
                parent=self
            )
            return
        self.on_apply(selected)
        self.destroy()


class TimesheetBlockDialog(ctk.CTkToplevel):
    def __init__(
        self,
        parent,
        target_date: date,
        on_save,
        block: Optional[TimesheetBlock] = None,
        existing_blocks: Optional[List[TimesheetBlock]] = None,
        app: Optional["ModernAwToKimaiApp"] = None
    ):
        super().__init__(parent)
        self.parent_app = app or parent
        self.target_date = target_date
        self.on_save = on_save
        self.block = block
        self.existing_blocks = existing_blocks or []
        self._updating_times = False

        self.is_edit = block is not None
        self.title("Modifica intervallo" if self.is_edit else "Nuovo intervallo")
        self.geometry("540x520")
        self.resizable(False, False)
        self.transient(parent)
        self.grab_set()

        self.project_options: Dict[str, int] = {}
        self.activity_options: Dict[str, int] = {}

        self._build_project_options()
        self._build_ui()
        self._populate_initial_values()
        self._update_overlap_and_validation()

        self.update_idletasks()
        px = parent.winfo_rootx() + (parent.winfo_width() - self.winfo_width()) // 2
        py = parent.winfo_rooty() + (parent.winfo_height() - self.winfo_height()) // 2
        self.geometry(f"+{max(0, px)}+{max(0, py)}")

    def _build_project_options(self):
        items = []
        for pid, info in self.parent_app.projects_cache.items():
            cust = (info.get("customer") or "").strip()
            name = (info.get("name") or f"Progetto #{pid}").strip()
            label = f"{cust} — {name}" if cust else name
            items.append((label.lower(), f"{label} [#{pid}]", pid))

        if not items:
            seen_pids = set()
            for r in self.parent_app.config.get("rules", []):
                pid = r.get("project_id")
                if pid is None or pid in seen_pids:
                    continue
                seen_pids.add(pid)
                name = r.get("name", f"Progetto #{pid}")
                items.append((name.lower(), f"{name} [#{pid}]", pid))

        if self.block and self.block.project_id is not None:
            if not any(pid == self.block.project_id for _, _, pid in items):
                name = self.block.rule_name or f"Progetto #{self.block.project_id}"
                items.append((name.lower(), f"{name} [#{self.block.project_id}]", self.block.project_id))

        items.sort(key=lambda x: x[0])
        for _, label, pid in items:
            self.project_options[label] = pid

    def _get_activity_options_for_project(self, project_id: Optional[int]) -> Dict[str, int]:
        items = []
        raw_acts = self.parent_app.activities_raw_cache
        if raw_acts:
            for a in raw_acts:
                a_proj = a.get("project")
                if a_proj is None or a_proj == project_id:
                    a_id = a["id"]
                    a_name = a.get("name", f"Attività #{a_id}")
                    suffix = " (Progetto)" if a_proj is not None else ""
                    items.append((a_name.lower(), f"{a_name}{suffix} [#{a_id}]", a_id))
        else:
            seen_aids = set()
            for r in self.parent_app.config.get("rules", []):
                aid = r.get("activity_id")
                if aid is None or aid in seen_aids:
                    continue
                seen_aids.add(aid)
                name = self.parent_app.activities_cache.get(aid, f"Attività #{aid}")
                items.append((name.lower(), f"{name} [#{aid}]", aid))
            default_aid = self.parent_app.config.get("settings", {}).get("default_activity_id")
            if default_aid is not None and default_aid not in seen_aids:
                name = self.parent_app.activities_cache.get(default_aid, f"Attività #{default_aid}")
                items.append((name.lower(), f"{name} [#{default_aid}]", default_aid))

        if self.block and self.block.activity_id is not None:
            if not any(aid == self.block.activity_id for _, _, aid in items):
                name = self.parent_app.activities_cache.get(
                    self.block.activity_id, f"Attività #{self.block.activity_id}"
                )
                items.append((name.lower(), f"{name} [#{self.block.activity_id}]", self.block.activity_id))

        items.sort(key=lambda x: x[0])
        return {label: aid for _, label, aid in items}

    def _build_ui(self):
        container = ctk.CTkFrame(self, fg_color="transparent")
        container.pack(fill="both", expand=True, padx=22, pady=18)

        title_text = "Modifica intervallo" if self.is_edit else "Aggiungi nuovo intervallo"
        ctk.CTkLabel(
            container,
            text=title_text,
            font=ctk.CTkFont(size=16, weight="bold")
        ).pack(anchor="w")

        ctk.CTkLabel(
            container,
            text=f"Data: {self.target_date.strftime('%d/%m/%Y')}",
            font=ctk.CTkFont(size=12),
            text_color=("gray40", "gray65")
        ).pack(anchor="w", pady=(2, 14))

        time_row = ctk.CTkFrame(container, fg_color="transparent")
        time_row.pack(fill="x", pady=(0, 6))

        col_start = ctk.CTkFrame(time_row, fg_color="transparent")
        col_start.pack(side="left", fill="x", expand=True, padx=(0, 8))
        ctk.CTkLabel(col_start, text="INIZIO (HH:MM)", font=ctk.CTkFont(size=10, weight="bold"), text_color=("gray40", "gray65")).pack(anchor="w")
        self.var_start = tk.StringVar()
        self.entry_start = ctk.CTkEntry(col_start, textvariable=self.var_start, height=34, justify="center", font=ctk.CTkFont(size=13, weight="bold"))
        self.entry_start.pack(fill="x", pady=(3, 0))

        col_end = ctk.CTkFrame(time_row, fg_color="transparent")
        col_end.pack(side="left", fill="x", expand=True, padx=4)
        ctk.CTkLabel(col_end, text="FINE (HH:MM)", font=ctk.CTkFont(size=10, weight="bold"), text_color=("gray40", "gray65")).pack(anchor="w")
        self.var_end = tk.StringVar()
        self.entry_end = ctk.CTkEntry(col_end, textvariable=self.var_end, height=34, justify="center", font=ctk.CTkFont(size=13, weight="bold"))
        self.entry_end.pack(fill="x", pady=(3, 0))

        col_dur = ctk.CTkFrame(time_row, fg_color="transparent")
        col_dur.pack(side="left", fill="x", expand=True, padx=(8, 0))
        ctk.CTkLabel(col_dur, text="DURATA (HH:MM o min)", font=ctk.CTkFont(size=10, weight="bold"), text_color=("gray40", "gray65")).pack(anchor="w")
        self.var_duration = tk.StringVar()
        self.entry_duration = ctk.CTkEntry(col_dur, textvariable=self.var_duration, height=34, justify="center", font=ctk.CTkFont(size=13, weight="bold"))
        self.entry_duration.pack(fill="x", pady=(3, 0))

        ctk.CTkLabel(
            container,
            text="Modificando Inizio o Fine si aggiorna la Durata; modificando la Durata (es. 01:30, 90, 1h30m) si aggiorna la Fine.",
            font=ctk.CTkFont(size=10),
            text_color=("gray45", "gray60"),
            wraplength=490,
            justify="left"
        ).pack(anchor="w", pady=(2, 12))

        ctk.CTkLabel(container, text="PROGETTO", font=ctk.CTkFont(size=10, weight="bold"), text_color=("gray40", "gray65")).pack(anchor="w")
        proj_labels = list(self.project_options.keys()) if self.project_options else ["Nessun progetto disponibile"]
        self.var_project = tk.StringVar(value=proj_labels[0])
        self.menu_project = ctk.CTkOptionMenu(
            container,
            variable=self.var_project,
            values=proj_labels,
            height=34,
            dynamic_resizing=False,
            command=self._on_project_changed
        )
        self.menu_project.pack(fill="x", pady=(3, 12))

        ctk.CTkLabel(container, text="ATTIVITÀ", font=ctk.CTkFont(size=10, weight="bold"), text_color=("gray40", "gray65")).pack(anchor="w")
        self.var_activity = tk.StringVar()
        self.menu_activity = ctk.CTkOptionMenu(
            container,
            variable=self.var_activity,
            values=["Nessuna attività"],
            height=34,
            dynamic_resizing=False
        )
        self.menu_activity.pack(fill="x", pady=(3, 12))

        ctk.CTkLabel(container, text="DESCRIZIONE (OPZIONALE)", font=ctk.CTkFont(size=10, weight="bold"), text_color=("gray40", "gray65")).pack(anchor="w")
        self.entry_desc = ctk.CTkEntry(container, height=34, placeholder_text="Es. Call cliente, analisi, sviluppo feature...")
        self.entry_desc.pack(fill="x", pady=(3, 10))

        self.lbl_feedback = ctk.CTkLabel(
            container,
            text="",
            font=ctk.CTkFont(size=11, weight="bold"),
            text_color=("#dc2626", "#f87171"),
            wraplength=490,
            justify="left"
        )
        self.lbl_feedback.pack(anchor="w", pady=(2, 8))

        btn_row = ctk.CTkFrame(container, fg_color="transparent")
        btn_row.pack(fill="x", side="bottom", pady=(6, 0))

        btn_cancel = ctk.CTkButton(
            btn_row,
            text="Annulla",
            width=110,
            height=36,
            fg_color=("gray80", "gray30"),
            text_color=("gray10", "gray90"),
            hover_color=("gray70", "gray40"),
            command=self.destroy
        )
        btn_cancel.pack(side="right", padx=(8, 0))

        self.btn_save = ctk.CTkButton(
            btn_row,
            text="Salva modifiche" if self.is_edit else "Aggiungi intervallo",
            width=160,
            height=36,
            fg_color="#107c41",
            hover_color="#0e6b38",
            font=ctk.CTkFont(size=13, weight="bold"),
            command=self._on_save
        )
        self.btn_save.pack(side="right")

        self.var_start.trace_add("write", lambda *_: self._on_start_or_end_changed())
        self.var_end.trace_add("write", lambda *_: self._on_start_or_end_changed())
        self.var_duration.trace_add("write", lambda *_: self._on_duration_changed())

    def _populate_initial_values(self):
        self._updating_times = True
        try:
            if self.block:
                self.var_start.set(self.block.start.strftime("%H:%M"))
                self.var_end.set(self.block.end.strftime("%H:%M"))
                total_mins = max(0, int(round(self.block.total_span_seconds / 60)))
                self.var_duration.set(f"{total_mins // 60:02d}:{total_mins % 60:02d}")

                for label, pid in self.project_options.items():
                    if pid == self.block.project_id:
                        self.var_project.set(label)
                        break

                self._reload_activities_menu(preferred_activity_id=self.block.activity_id)

                if self.block.custom_description is not None:
                    self.entry_desc.insert(0, self.block.custom_description)
                elif self.block.sample_titles:
                    self.entry_desc.insert(0, "Finestre: " + "; ".join(self.block.sample_titles[:3]))
            else:
                now_local = datetime.now()
                if self.target_date == date.today():
                    default_end = now_local.replace(second=0, microsecond=0)
                    default_start = default_end - timedelta(minutes=30)
                    if default_start.date() != self.target_date:
                        default_start = datetime.combine(self.target_date, time(9, 0))
                        default_end = datetime.combine(self.target_date, time(9, 30))
                else:
                    default_start = datetime.combine(self.target_date, time(9, 0))
                    default_end = datetime.combine(self.target_date, time(10, 0))

                self.var_start.set(default_start.strftime("%H:%M"))
                self.var_end.set(default_end.strftime("%H:%M"))
                diff_mins = max(1, int(round((default_end - default_start).total_seconds() / 60)))
                self.var_duration.set(f"{diff_mins // 60:02d}:{diff_mins % 60:02d}")

                selected_pid = self.project_options.get(self.var_project.get())
                default_aid = self.parent_app.config.get("settings", {}).get("default_activity_id")
                self._reload_activities_menu(preferred_activity_id=default_aid if selected_pid is not None else None)
        finally:
            self._updating_times = False

    def _on_project_changed(self, _value: str):
        current_aid = self.activity_options.get(self.var_activity.get())
        self._reload_activities_menu(preferred_activity_id=current_aid)
        self._update_overlap_and_validation()

    def _reload_activities_menu(self, preferred_activity_id: Optional[int] = None):
        pid = self.project_options.get(self.var_project.get())
        self.activity_options = self._get_activity_options_for_project(pid)
        labels = list(self.activity_options.keys()) if self.activity_options else ["Nessuna attività disponibile"]
        self.menu_activity.configure(values=labels)

        selected_label = labels[0]
        if preferred_activity_id is not None:
            for lbl, aid in self.activity_options.items():
                if aid == preferred_activity_id:
                    selected_label = lbl
                    break
        self.var_activity.set(selected_label)

    @staticmethod
    def _parse_hhmm(raw: str) -> Optional[time]:
        text = raw.strip()
        match = re.fullmatch(r"([01]?\d|2[0-3]):([0-5]\d)", text)
        if not match:
            return None
        return time(int(match.group(1)), int(match.group(2)))

    @staticmethod
    def _parse_duration_minutes(raw: str) -> Optional[int]:
        text = raw.strip().lower()
        if not text:
            return None
        m_colon = re.fullmatch(r"(\d{1,2}):([0-5]\d)", text)
        if m_colon:
            return int(m_colon.group(1)) * 60 + int(m_colon.group(2))
        m_hm = re.fullmatch(r"(\d+)\s*h(?:\s*(\d{1,2})\s*m?)?", text)
        if m_hm:
            return int(m_hm.group(1)) * 60 + int(m_hm.group(2) or 0)
        m_min = re.fullmatch(r"(\d+)\s*m?", text)
        if m_min:
            return int(m_min.group(1))
        return None

    def _on_start_or_end_changed(self):
        if self._updating_times:
            return
        t_start = self._parse_hhmm(self.var_start.get())
        t_end = self._parse_hhmm(self.var_end.get())
        if t_start and t_end:
            dt_start = datetime.combine(self.target_date, t_start)
            dt_end = datetime.combine(self.target_date, t_end)
            diff_mins = int(round((dt_end - dt_start).total_seconds() / 60))
            if diff_mins > 0:
                self._updating_times = True
                try:
                    self.var_duration.set(f"{diff_mins // 60:02d}:{diff_mins % 60:02d}")
                finally:
                    self._updating_times = False
        self._update_overlap_and_validation()

    def _on_duration_changed(self):
        if self._updating_times:
            return
        t_start = self._parse_hhmm(self.var_start.get())
        dur_mins = self._parse_duration_minutes(self.var_duration.get())
        if t_start and dur_mins is not None and dur_mins > 0:
            dt_start = datetime.combine(self.target_date, t_start)
            dt_end = dt_start + timedelta(minutes=dur_mins)
            if dt_end.date() == self.target_date:
                self._updating_times = True
                try:
                    self.var_end.set(dt_end.strftime("%H:%M"))
                finally:
                    self._updating_times = False
            else:
                self.lbl_feedback.configure(
                    text="La durata supera la mezzanotte (23:59) della data selezionata.",
                    text_color=("#dc2626", "#f87171")
                )
                self.btn_save.configure(state="disabled")
                return
        self._update_overlap_and_validation()

    def _validate(self) -> tuple[bool, Optional[str], Optional[datetime], Optional[datetime]]:
        t_start = self._parse_hhmm(self.var_start.get())
        t_end = self._parse_hhmm(self.var_end.get())
        if not t_start or not t_end:
            return False, "Inserisci orari validi nel formato HH:MM (es. 09:30).", None, None

        dt_start = datetime.combine(self.target_date, t_start).astimezone()
        dt_end = datetime.combine(self.target_date, t_end).astimezone()
        if dt_end <= dt_start:
            return False, "L'orario di fine deve essere successivo a quello di inizio.", None, None

        if self.project_options.get(self.var_project.get()) is None:
            return False, "Nessun progetto disponibile. Verifica la connessione a Kimai o le regole.", None, None

        if self.activity_options.get(self.var_activity.get()) is None:
            return False, "Seleziona un'attività valida.", None, None

        return True, None, dt_start, dt_end

    def _update_overlap_and_validation(self):
        ok, err, dt_start, dt_end = self._validate()
        if not ok:
            self.lbl_feedback.configure(text=err, text_color=("#dc2626", "#f87171"))
            self.btn_save.configure(state="disabled")
            return

        overlaps = []
        for other in self.existing_blocks:
            if other is self.block:
                continue
            if dt_start < other.end and dt_end > other.start:
                overlaps.append(f"{other.start.strftime('%H:%M')}-{other.end.strftime('%H:%M')}")

        if overlaps:
            self.lbl_feedback.configure(
                text=f"Attenzione: si sovrappone a {', '.join(overlaps[:3])}.",
                text_color=("#d97706", "#fbbf24")
            )
        else:
            self.lbl_feedback.configure(text="")
        self.btn_save.configure(state="normal")

    def _on_save(self):
        ok, err, dt_start, dt_end = self._validate()
        if not ok:
            self.lbl_feedback.configure(text=err, text_color=("#dc2626", "#f87171"))
            return

        project_id = self.project_options[self.var_project.get()]
        activity_id = self.activity_options[self.var_activity.get()]
        proj_info = self.parent_app.projects_cache.get(project_id, {})
        rule_name = proj_info.get("name") or self.var_project.get().rsplit(" [#", 1)[0]
        description = self.entry_desc.get().strip()

        self.on_save(dt_start, dt_end, project_id, activity_id, rule_name, description)
        self.destroy()


class DayDetailDialog(ctk.CTkToplevel):
    def __init__(
        self,
        parent_app: "ModernAwToKimaiApp",
        target_date: date,
        matched_blocks: List[TimesheetBlock],
        unmatched_blocks: List[TimesheetBlock],
        on_change
    ):
        super().__init__(parent_app)
        self.parent_app = parent_app
        self.target_date = target_date
        self.matched_blocks = matched_blocks
        self.unmatched_blocks = unmatched_blocks
        self.on_change = on_change

        day_label = f"{WEEKDAY_FULL_IT[target_date.weekday()]} {target_date.strftime('%d/%m/%Y')}"
        self.title(f"Dettaglio giorno — {day_label}")
        self.geometry("1080x680")
        self.minsize(920, 520)
        self.transient(parent_app)
        self.grab_set()

        self._build_ui(day_label)
        self._render_day()

        self.update_idletasks()
        px = parent_app.winfo_rootx() + (parent_app.winfo_width() - self.winfo_width()) // 2
        py = parent_app.winfo_rooty() + (parent_app.winfo_height() - self.winfo_height()) // 2
        self.geometry(f"+{max(0, px)}+{max(0, py)}")

    def _build_ui(self, day_label: str):
        header = ctk.CTkFrame(self, corner_radius=0, height=54)
        header.pack(fill="x", side="top")

        ctk.CTkLabel(
            header,
            text=f"📅 Dettaglio: {day_label}",
            font=ctk.CTkFont(size=16, weight="bold")
        ).pack(side="left", padx=20, pady=12)

        stats_frame = ctk.CTkFrame(self, fg_color="transparent")
        stats_frame.pack(fill="x", padx=18, pady=(10, 6))

        c1 = ctk.CTkFrame(stats_frame, corner_radius=10, height=62)
        c1.pack(side="left", fill="both", expand=True, padx=(0, 8))
        ctk.CTkLabel(c1, text="TEMPO DA INVIARE", font=ctk.CTkFont(size=10, weight="bold"), text_color=("gray40", "gray60")).pack(anchor="w", padx=14, pady=(6, 0))
        self.lbl_kimai_time = ctk.CTkLabel(c1, text="0h 00m", font=ctk.CTkFont(size=19, weight="bold"), text_color=("#2ecc71", "#2ecc71"))
        self.lbl_kimai_time.pack(anchor="w", padx=14, pady=(0, 6))

        c2 = ctk.CTkFrame(stats_frame, corner_radius=10, height=62)
        c2.pack(side="left", fill="both", expand=True, padx=(0, 8))
        ctk.CTkLabel(c2, text="BLOCCHI CONSOLIDATI", font=ctk.CTkFont(size=10, weight="bold"), text_color=("gray40", "gray60")).pack(anchor="w", padx=14, pady=(6, 0))
        self.lbl_blocks_count = ctk.CTkLabel(c2, text="0 blocchi", font=ctk.CTkFont(size=19, weight="bold"), text_color=("#3498db", "#3498db"))
        self.lbl_blocks_count.pack(anchor="w", padx=14, pady=(0, 6))

        c3 = ctk.CTkFrame(stats_frame, corner_radius=10, height=62)
        c3.pack(side="left", fill="both", expand=True)
        ctk.CTkLabel(c3, text="NON RICONOSCIUTO", font=ctk.CTkFont(size=10, weight="bold"), text_color=("gray40", "gray60")).pack(anchor="w", padx=14, pady=(6, 0))
        self.lbl_unmatched_time = ctk.CTkLabel(c3, text="0m", font=ctk.CTkFont(size=19, weight="bold"), text_color=("#e67e22", "#e67e22"))
        self.lbl_unmatched_time.pack(anchor="w", padx=14, pady=(0, 6))

        self.tabview = ctk.CTkTabview(self, corner_radius=10)
        self.tabview.pack(fill="both", expand=True, padx=18, pady=(4, 8))

        self.tab_kimai = self.tabview.add(" 🕒 Intervalli pronti per Kimai ")
        self.tab_unmatched = self.tabview.add(" ❓ Attività non riconosciute ")

        toolbar = ctk.CTkFrame(self.tab_kimai, height=34, fg_color="transparent")
        toolbar.pack(fill="x", padx=8, pady=(2, 6))

        ctk.CTkButton(
            toolbar,
            text="+ Nuovo intervallo",
            width=140,
            height=28,
            fg_color="#107c41",
            hover_color="#0e6b38",
            font=ctk.CTkFont(size=12, weight="bold"),
            command=self._open_new_block_dialog
        ).pack(side="left", padx=(2, 12))

        ctk.CTkLabel(
            toolbar,
            text="Usa ✎ per modificare o 🗑 per eliminare un intervallo.",
            font=ctk.CTkFont(size=11, slant="italic"),
            text_color=("gray45", "gray60")
        ).pack(side="left", padx=4)

        hdr = ctk.CTkFrame(self.tab_kimai, height=28, fg_color="transparent")
        hdr.pack(fill="x", padx=10, pady=(2, 6))
        ctk.CTkLabel(hdr, text="AZIONI", width=80, anchor="w", font=ctk.CTkFont(size=11, weight="bold"), text_color=("gray40", "gray60")).pack(side="left")
        ctk.CTkLabel(hdr, text="ORARIO", width=125, anchor="w", font=ctk.CTkFont(size=11, weight="bold"), text_color=("gray40", "gray60")).pack(side="left")
        ctk.CTkLabel(hdr, text="DURATA", width=85, anchor="w", font=ctk.CTkFont(size=11, weight="bold"), text_color=("gray40", "gray60")).pack(side="left")
        ctk.CTkLabel(hdr, text="CLIENTE", width=155, anchor="w", font=ctk.CTkFont(size=11, weight="bold"), text_color=("gray40", "gray60")).pack(side="left")
        ctk.CTkLabel(hdr, text="PROGETTO", width=190, anchor="w", font=ctk.CTkFont(size=11, weight="bold"), text_color=("gray40", "gray60")).pack(side="left")
        ctk.CTkLabel(hdr, text="ATTIVITÀ", width=100, anchor="w", font=ctk.CTkFont(size=11, weight="bold"), text_color=("gray40", "gray60")).pack(side="left")
        ctk.CTkLabel(hdr, text="FINESTRE CAMPIONATE", anchor="w", font=ctk.CTkFont(size=11, weight="bold"), text_color=("gray40", "gray60")).pack(side="left", fill="x", expand=True)

        self.scroll_matched = ctk.CTkScrollableFrame(self.tab_kimai, corner_radius=8)
        self.scroll_matched.pack(fill="both", expand=True, padx=5, pady=(0, 5))

        hdr_u = ctk.CTkFrame(self.tab_unmatched, height=28, fg_color="transparent")
        hdr_u.pack(fill="x", padx=10, pady=(2, 6))
        ctk.CTkLabel(hdr_u, text="ORARIO", width=125, anchor="w", font=ctk.CTkFont(size=11, weight="bold"), text_color=("gray40", "gray60")).pack(side="left")
        ctk.CTkLabel(hdr_u, text="DURATA", width=85, anchor="w", font=ctk.CTkFont(size=11, weight="bold"), text_color=("gray40", "gray60")).pack(side="left")
        ctk.CTkLabel(hdr_u, text="APPLICAZIONI", width=220, anchor="w", font=ctk.CTkFont(size=11, weight="bold"), text_color=("gray40", "gray60")).pack(side="left")
        ctk.CTkLabel(hdr_u, text="TITOLI FINESTRE", anchor="w", font=ctk.CTkFont(size=11, weight="bold"), text_color=("gray40", "gray60")).pack(side="left", fill="x", expand=True)

        self.scroll_unmatched = ctk.CTkScrollableFrame(self.tab_unmatched, corner_radius=8)
        self.scroll_unmatched.pack(fill="both", expand=True, padx=5, pady=(0, 5))

        bottom = ctk.CTkFrame(self, corner_radius=0, height=54)
        bottom.pack(fill="x", side="bottom")

        ctk.CTkLabel(
            bottom,
            text="Le modifiche vengono salvate subito nel riepilogo del periodo per l'invio batch.",
            font=ctk.CTkFont(size=11, slant="italic"),
            text_color=("gray40", "gray65")
        ).pack(side="left", padx=20)

        ctk.CTkButton(
            bottom,
            text="Chiudi",
            width=110,
            height=34,
            fg_color=("#1f6aa5", "#1f6aa5"),
            font=ctk.CTkFont(size=12, weight="bold"),
            command=self.destroy
        ).pack(side="right", padx=20, pady=10)

    def _render_day(self):
        for w in self.scroll_matched.winfo_children():
            w.destroy()
        for w in self.scroll_unmatched.winfo_children():
            w.destroy()

        total_kimai_secs = 0.0
        total_unmatched_secs = 0.0

        if not self.matched_blocks:
            ctk.CTkLabel(
                self.scroll_matched,
                text="Nessun intervallo registrato per questa data. Usa \"+ Nuovo intervallo\" per aggiungerne uno.",
                font=ctk.CTkFont(size=13, slant="italic"),
                text_color=("gray50", "gray60")
            ).pack(pady=40)
        else:
            for idx, b in enumerate(self.matched_blocks):
                total_kimai_secs += b.total_span_seconds
                proj_info = self.parent_app.projects_cache.get(b.project_id, {})
                proj_name = proj_info.get("name") or b.rule_name
                cust_name = proj_info.get("customer", "-")
                act_name = self.parent_app.activities_cache.get(b.activity_id, f"Attività #{b.activity_id}")

                time_span = f"{b.start.strftime('%H:%M')} - {b.end.strftime('%H:%M')}"
                dur_str = format_duration(b.total_span_seconds)
                if b.is_manual:
                    prefix = "[Manuale]"
                    raw_details = b.custom_description or ""
                elif b.is_modified:
                    prefix = f"[Modificato | Attivo: {format_duration(b.active_duration)}]"
                    if b.custom_description is not None:
                        raw_details = b.custom_description
                    else:
                        raw_details = " | ".join(b.sample_titles[:3]) if b.sample_titles else ", ".join(list(b.apps)[:2])
                else:
                    prefix = f"[Attivo: {format_duration(b.active_duration)}]"
                    raw_details = " | ".join(b.sample_titles[:3]) if b.sample_titles else ", ".join(list(b.apps)[:2])
                details = f"{prefix} {raw_details}".strip()

                badge_fg = ("#ede9fe", "#4c1d95") if b.is_manual else (("#fef3c7", "#78350f") if b.is_modified else ("#dbeafe", "#1e3a8a"))
                badge_text = ("#5b21b6", "#ddd6fe") if b.is_manual else (("#92400e", "#fde68a") if b.is_modified else ("#1e40af", "#93c5fd"))

                row = ctk.CTkFrame(self.scroll_matched, corner_radius=8, fg_color=("gray92", "#23272d"), height=46)
                row.pack(fill="x", pady=3, padx=2)

                ctk.CTkButton(
                    row,
                    text="✎",
                    width=32,
                    height=28,
                    fg_color=("gray80", "#323842"),
                    hover_color=("gray70", "#4b5563"),
                    text_color=("gray10", "gray90"),
                    command=lambda i=idx: self._open_edit_block_dialog(i)
                ).pack(side="left", padx=(8, 4), pady=6)

                ctk.CTkButton(
                    row,
                    text="🗑",
                    width=32,
                    height=28,
                    fg_color=("#fee2e2", "#450a0a"),
                    hover_color=("#fecaca", "#7f1d1d"),
                    text_color=("#dc2626", "#fca5a5"),
                    command=lambda i=idx: self._delete_block(i)
                ).pack(side="left", padx=(0, 10), pady=6)

                ctk.CTkLabel(
                    row,
                    text=time_span,
                    width=115,
                    font=ctk.CTkFont(size=12, weight="bold"),
                    fg_color=badge_fg,
                    text_color=badge_text,
                    corner_radius=6
                ).pack(side="left", padx=(0, 10), pady=6)

                ctk.CTkLabel(
                    row,
                    text=dur_str,
                    width=75,
                    anchor="w",
                    font=ctk.CTkFont(size=12, weight="bold"),
                    text_color=("#16a34a", "#4ade80")
                ).pack(side="left", padx=(0, 10))

                ctk.CTkLabel(
                    row,
                    text=cust_name,
                    width=145,
                    anchor="w",
                    font=ctk.CTkFont(size=12, weight="bold")
                ).pack(side="left", padx=(0, 10))

                ctk.CTkLabel(
                    row,
                    text=proj_name,
                    width=180,
                    anchor="w",
                    font=ctk.CTkFont(size=12)
                ).pack(side="left", padx=(0, 10))

                ctk.CTkLabel(
                    row,
                    text=act_name,
                    width=90,
                    font=ctk.CTkFont(size=11, weight="bold"),
                    fg_color=("gray82", "#323842"),
                    text_color=("gray20", "gray85"),
                    corner_radius=6
                ).pack(side="left", padx=(0, 12), pady=6)

                ctk.CTkLabel(
                    row,
                    text=details,
                    width=0,
                    anchor="w",
                    font=ctk.CTkFont(size=11),
                    text_color=("gray40", "gray55")
                ).pack(side="left", fill="x", expand=True, padx=(0, 10))

        if not self.unmatched_blocks:
            ctk.CTkLabel(
                self.scroll_unmatched,
                text="Tutte le attività di questa data sono state riconosciute!",
                font=ctk.CTkFont(size=13, slant="italic"),
                text_color=("#16a34a", "#4ade80")
            ).pack(pady=40)
        else:
            for b in self.unmatched_blocks:
                total_unmatched_secs += b.total_span_seconds
                time_span = f"{b.start.strftime('%H:%M')} - {b.end.strftime('%H:%M')}"
                dur_str = format_duration(b.total_span_seconds)
                apps_str = ", ".join(list(b.apps)[:3])
                raw_titles = " | ".join(b.sample_titles[:3])
                titles_str = f"[Attivo: {format_duration(b.active_duration)}] {raw_titles}" if raw_titles else f"[Attivo: {format_duration(b.active_duration)}]"

                row = ctk.CTkFrame(self.scroll_unmatched, corner_radius=8, fg_color=("gray92", "#23272d"), height=46)
                row.pack(fill="x", pady=3, padx=2)

                ctk.CTkLabel(
                    row,
                    text=time_span,
                    width=115,
                    font=ctk.CTkFont(size=12, weight="bold"),
                    fg_color=("gray80", "#3a3f4a"),
                    corner_radius=6
                ).pack(side="left", padx=(8, 10), pady=6)

                ctk.CTkLabel(
                    row,
                    text=dur_str,
                    width=75,
                    anchor="w",
                    font=ctk.CTkFont(size=12, weight="bold"),
                    text_color=("#ea580c", "#fb923c")
                ).pack(side="left", padx=(0, 10))

                ctk.CTkLabel(
                    row,
                    text=apps_str,
                    width=210,
                    anchor="w",
                    font=ctk.CTkFont(size=12, weight="bold")
                ).pack(side="left", padx=(0, 10))

                ctk.CTkLabel(
                    row,
                    text=titles_str,
                    width=0,
                    anchor="w",
                    font=ctk.CTkFont(size=11),
                    text_color=("gray40", "gray55")
                ).pack(side="left", fill="x", expand=True, padx=(0, 10))

        self.lbl_kimai_time.configure(text=format_duration(total_kimai_secs))
        self.lbl_blocks_count.configure(text=f"{len(self.matched_blocks)} blocchi")
        self.lbl_unmatched_time.configure(text=format_duration(total_unmatched_secs))

    def _open_new_block_dialog(self):
        def on_save(dt_start: datetime, dt_end: datetime, project_id: int, activity_id: int, rule_name: str, description: str):
            duration = (dt_end - dt_start).total_seconds()
            new_block = TimesheetBlock(
                project_id=project_id,
                activity_id=activity_id,
                rule_name=rule_name,
                start=dt_start,
                end=dt_end,
                active_duration=duration,
                apps=set(),
                sample_titles=[],
                is_unmatched=False,
                is_manual=True,
                is_modified=False,
                custom_description=description
            )
            self.matched_blocks.append(new_block)
            self.matched_blocks.sort(key=lambda b: (b.start, b.end))
            self._render_day()
            self.on_change(self.target_date, self.matched_blocks)

        dlg = TimesheetBlockDialog(
            self,
            self.target_date,
            on_save=on_save,
            block=None,
            existing_blocks=self.matched_blocks,
            app=self.parent_app
        )
        self.wait_window(dlg)
        if self.winfo_exists():
            self.grab_set()
            self.focus_force()

    def _open_edit_block_dialog(self, idx: int):
        if idx < 0 or idx >= len(self.matched_blocks):
            return
        target_block = self.matched_blocks[idx]

        def on_save(dt_start: datetime, dt_end: datetime, project_id: int, activity_id: int, rule_name: str, description: str):
            target_block.start = dt_start
            target_block.end = dt_end
            target_block.project_id = project_id
            target_block.activity_id = activity_id
            target_block.rule_name = rule_name
            target_block.custom_description = description
            if target_block.is_manual:
                target_block.active_duration = target_block.total_span_seconds
            else:
                target_block.is_modified = True
            self.matched_blocks.sort(key=lambda b: (b.start, b.end))
            self._render_day()
            self.on_change(self.target_date, self.matched_blocks)

        dlg = TimesheetBlockDialog(
            self,
            self.target_date,
            on_save=on_save,
            block=target_block,
            existing_blocks=self.matched_blocks,
            app=self.parent_app
        )
        self.wait_window(dlg)
        if self.winfo_exists():
            self.grab_set()
            self.focus_force()

    def _delete_block(self, idx: int):
        if idx < 0 or idx >= len(self.matched_blocks):
            return
        b = self.matched_blocks[idx]
        proj_info = self.parent_app.projects_cache.get(b.project_id, {})
        proj_name = proj_info.get("name") or b.rule_name
        confirm = messagebox.askyesno(
            "Elimina intervallo",
            f"Rimuovere questo intervallo dalla lista da inviare a Kimai?\n\n"
            f"• Orario: {b.start.strftime('%H:%M')} - {b.end.strftime('%H:%M')}\n"
            f"• Progetto: {proj_name}",
            icon="question",
            parent=self
        )
        if not confirm:
            return
        self.matched_blocks.pop(idx)
        self._render_day()
        self.on_change(self.target_date, self.matched_blocks)


class ModernAwToKimaiApp(ctk.CTk):
    def __init__(self):
        super().__init__()

        # Registrazione ID processo per Windows Taskbar
        if sys.platform.startswith('win'):
            try:
                import ctypes
                ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(f"kitalii.timesheet.sync.{APP_VERSION}")
            except Exception:
                pass

        self.settings = load_settings()
        theme_mode = self.settings.get("theme", "dark")
        ctk.set_appearance_mode(theme_mode)
        ctk.set_default_color_theme("blue")

        self.title(f"ki-talii v{APP_VERSION} ➔ Kimai Sincronizzatore")
        self.geometry("1180x760")
        self.minsize(980, 580)

        # Icona finestra applicazione
        ico_file = get_resource_path(os.path.join("assets", "icon.ico"))
        png_file = get_resource_path(os.path.join("assets", "icon.png"))
        try:
            if sys.platform.startswith('win') and os.path.exists(ico_file):
                self.iconbitmap(ico_file)
            elif os.path.exists(png_file):
                img = tk.PhotoImage(file=png_file)
                self.iconphoto(False, img)
        except Exception as e:
            print(f"[AVVISO] Impossibile impostare icona finestra: {e}")

        # Configurazione unificata
        self.config = load_config()

        # Cache Kimai
        self.kimai_client: Optional[KimaiClient] = None
        self.projects_cache: Dict[int, Dict[str, str]] = {}
        self.activities_cache: Dict[int, str] = {}
        self.activities_raw_cache: List[Dict[str, Any]] = []
        self._init_kimai_client()

        # Stato
        self.view_mode = "day"  # "day" | "week" | "month"
        self.current_date = date.today()
        self.custom_range_active = False
        self.range_start: Optional[date] = None
        self.range_end: Optional[date] = None
        self._updating_range_inputs = False
        self.matched_blocks: List[TimesheetBlock] = []
        self.unmatched_blocks: List[TimesheetBlock] = []
        self.period_days_data: Dict[date, Dict[str, Any]] = {}
        self.day_check_vars: Dict[date, tk.BooleanVar] = {}
        self.var_show_empty_days = tk.BooleanVar(value=False)
        self.is_loading = False
        self.has_manual_changes = False
        self._load_request_id = 0
        self.msg_queue = queue.Queue()

        self._build_ui()
        self._update_navigation_ui()
        self._check_queue()
        self.after(100, self._initial_load)

    def _init_kimai_client(self):
        k_conf = self.config.get("kimai", {})
        if k_conf.get("base_url") and k_conf.get("token"):
            self.kimai_client = KimaiClient(
                base_url=k_conf["base_url"],
                token=k_conf["token"],
                username=k_conf.get("username")
            )

    def _check_queue(self):
        try:
            while not self.msg_queue.empty():
                msg_type, data = self.msg_queue.get_nowait()
                if msg_type == "status":
                    self.lbl_status.configure(text=data)
                elif msg_type == "server_status":
                    self.lbl_server_status.configure(text=data)
                elif msg_type == "aw_offline":
                    self._show_aw_warning_banner(True)
                elif msg_type == "aw_online":
                    self._show_aw_warning_banner(False)
                elif msg_type == "initial_loaded":
                    self.load_current_period()
                elif msg_type == "blocks":
                    req_id, matched, unmatched = data
                    if req_id == self._load_request_id:
                        self._render_blocks(matched, unmatched)
                elif msg_type == "period_data":
                    req_id, period_days_data = data
                    if req_id == self._load_request_id:
                        self._render_period_grid(period_days_data, reset_manual=True)
                elif msg_type == "finish_loading":
                    self._finish_loading()
                elif msg_type == "error":
                    self._show_error(data)
                elif msg_type == "sync_complete":
                    inserted, skipped, errors = data
                    self._on_sync_complete(inserted, skipped, errors)
                elif msg_type == "ai_analysis_complete":
                    result, block_registry, period_label, model_name = data
                    self._on_ai_analysis_complete(result, block_registry, period_label, model_name)
        except Exception as e:
            print(f"Queue error: {e}")
        finally:
            self.after(50, self._check_queue)

    def _build_ui(self):
        # ---------------------------------------------------------------------
        # BANNER DI AVVISO ACTIVITYWATCHER NON INSTALLATO / OFFLINE
        # ---------------------------------------------------------------------
        self.aw_banner = ctk.CTkFrame(self, fg_color=("#fee2e2", "#450a0a"), height=42, corner_radius=0)

        lbl_aw_warn = ctk.CTkLabel(
            self.aw_banner,
            text="⚠️ ActivityWatcher non è attivo o non è installato sul tuo computer!",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color=("#991b1b", "#fca5a5")
        )
        lbl_aw_warn.pack(side="left", padx=20)

        btn_dl_aw = ctk.CTkButton(
            self.aw_banner,
            text="🌐 Scarica ActivityWatcher",
            height=28,
            fg_color="#dc2626",
            hover_color="#b91c1c",
            font=ctk.CTkFont(size=11, weight="bold"),
            command=open_activitywatcher_download_page
        )
        btn_dl_aw.pack(side="left", padx=10)

        btn_retry_aw = ctk.CTkButton(
            self.aw_banner,
            text="🔄 Riprova",
            height=28,
            width=70,
            fg_color=("gray75", "gray30"),
            text_color=("black", "white"),
            command=self._retry_aw_connection
        )
        btn_retry_aw.pack(side="left", padx=5)

        btn_close_banner = ctk.CTkButton(
            self.aw_banner,
            text="✕",
            width=28,
            height=28,
            fg_color="transparent",
            text_color=("gray30", "gray70"),
            command=lambda: self._show_aw_warning_banner(False)
        )
        btn_close_banner.pack(side="right", padx=15)

        # ---------------------------------------------------------------------
        # 1. TOP HEADER BAR
        # ---------------------------------------------------------------------
        self.header_frame = ctk.CTkFrame(self, corner_radius=0, height=58)
        self.header_frame.pack(fill="x", side="top")

        self.logo_ctk = None
        png_file = get_resource_path(os.path.join("assets", "icon.png"))
        if os.path.exists(png_file):
            try:
                pil_logo = Image.open(png_file)
                self.logo_ctk = ctk.CTkImage(light_image=pil_logo, dark_image=pil_logo, size=(28, 28))
            except Exception as e:
                print(f"[AVVISO] Impossibile caricare logo header: {e}")

        lbl_brand = ctk.CTkLabel(
            self.header_frame,
            text="  ki-talii" if self.logo_ctk else "⚡ ki-talii",
            image=self.logo_ctk,
            compound="left",
            font=ctk.CTkFont(size=18, weight="bold")
        )
        lbl_brand.pack(side="left", padx=(15, 20), pady=10)

        self.mode_switch = ctk.CTkSegmentedButton(
            self.header_frame,
            values=["Giorno", "Settimana", "Mese"],
            width=240,
            height=32,
            font=ctk.CTkFont(size=12, weight="bold"),
            command=self._on_mode_change
        )
        self.mode_switch.set("Giorno")
        self.mode_switch.pack(side="left", padx=(0, 14), pady=10)

        self.btn_settings = ctk.CTkButton(
            self.header_frame,
            text="⚙️ Impostazioni",
            width=120,
            height=32,
            fg_color=("gray85", "gray25"),
            text_color=("gray10", "gray90"),
            hover_color=("gray75", "gray35"),
            command=self._open_settings
        )
        self.btn_settings.pack(side="left", padx=4, pady=10)

        self.theme_switch = ctk.CTkSegmentedButton(
            self.header_frame,
            values=["🌙 Dark", "☀️ Light"],
            width=135,
            height=32,
            command=self._on_theme_change
        )
        current_theme_label = "🌙 Dark" if self.settings.get("theme") == "dark" else "☀️ Light"
        self.theme_switch.set(current_theme_label)
        self.theme_switch.pack(side="right", padx=(10, 20), pady=10)

        self.lbl_server_status = ctk.CTkLabel(
            self.header_frame,
            text="Verifica stato...",
            font=ctk.CTkFont(size=11, slant="italic"),
            text_color=("gray50", "gray60")
        )
        self.lbl_server_status.pack(side="right", padx=10)

        # ---------------------------------------------------------------------
        # 1B. BARRA NAVIGAZIONE PERIODO
        # ---------------------------------------------------------------------
        self.nav_frame = ctk.CTkFrame(self, corner_radius=0, height=44, fg_color=("gray90", "#1b1e23"))
        self.nav_frame.pack(fill="x", side="top")

        self.btn_prev = ctk.CTkButton(
            self.nav_frame,
            text="◀ Ieri",
            width=85,
            height=30,
            fg_color=("gray82", "gray25"),
            text_color=("gray10", "gray90"),
            hover_color=("gray75", "gray35"),
            command=self._on_prev_period
        )
        self.btn_prev.pack(side="left", padx=(18, 4), pady=7)

        self.period_selector_holder = ctk.CTkFrame(self.nav_frame, fg_color="transparent")
        self.period_selector_holder.pack(side="left", padx=2)

        self.var_date = tk.StringVar(value=self.current_date.strftime("%Y-%m-%d"))
        self.entry_date = ctk.CTkEntry(
            self.period_selector_holder,
            textvariable=self.var_date,
            width=120,
            height=30,
            font=ctk.CTkFont(size=12, weight="bold"),
            justify="center"
        )
        self.entry_date.pack(side="left")
        self.entry_date.bind("<Return>", lambda e: self._on_date_entered())

        self.lbl_period_range = ctk.CTkLabel(
            self.period_selector_holder,
            text="",
            width=185,
            height=30,
            font=ctk.CTkFont(size=12, weight="bold"),
            fg_color=("gray85", "#2a2d32"),
            corner_radius=6
        )

        self.btn_next = ctk.CTkButton(
            self.nav_frame,
            text="Domani ▶",
            width=90,
            height=30,
            fg_color=("gray82", "gray25"),
            text_color=("gray10", "gray90"),
            hover_color=("gray75", "gray35"),
            command=self._on_next_period
        )
        self.btn_next.pack(side="left", padx=4, pady=7)

        self.btn_cal = ctk.CTkButton(
            self.nav_frame,
            text="📅",
            width=36,
            height=30,
            fg_color=("gray82", "gray25"),
            text_color=("gray10", "gray90"),
            hover_color=("gray75", "gray35"),
            command=self._open_calendar
        )
        self.btn_cal.pack(side="left", padx=2, pady=7)

        self.btn_today = ctk.CTkButton(
            self.nav_frame,
            text="Oggi",
            width=95,
            height=30,
            command=self._on_today
        )
        self.btn_today.pack(side="left", padx=(4, 12), pady=7)

        self.btn_refresh = ctk.CTkButton(
            self.nav_frame,
            text="🔄 Ricarica",
            width=90,
            height=30,
            fg_color=("#1f6aa5", "#1f6aa5"),
            command=self._on_refresh_clicked
        )
        self.btn_refresh.pack(side="left", padx=2, pady=7)

        self.btn_ai_analyze = ctk.CTkButton(
            self.nav_frame,
            text="✨ Analizza con AI",
            width=135,
            height=30,
            fg_color=("#6d28d9", "#5b21b6"),
            hover_color=("#5b21b6", "#4c1d95"),
            font=ctk.CTkFont(size=12, weight="bold"),
            command=self._on_analyze_with_ai_clicked
        )
        self.btn_ai_analyze.pack(side="left", padx=(10, 2), pady=7)

        # ---------------------------------------------------------------------
        # 2. METRICS / STATS CARDS
        # ---------------------------------------------------------------------
        stats_frame = ctk.CTkFrame(self, fg_color="transparent")
        stats_frame.pack(fill="x", padx=20, pady=(12, 8))

        self.card_kimai = ctk.CTkFrame(stats_frame, corner_radius=10, height=70)
        self.card_kimai.pack(side="left", fill="both", expand=True, padx=(0, 10))
        ctk.CTkLabel(self.card_kimai, text="TEMPO DA INVIARE", font=ctk.CTkFont(size=10, weight="bold"), text_color=("gray40", "gray60")).pack(anchor="w", padx=15, pady=(8, 0))
        self.lbl_kimai_time = ctk.CTkLabel(self.card_kimai, text="0h 00m", font=ctk.CTkFont(size=22, weight="bold"), text_color=("#2ecc71", "#2ecc71"))
        self.lbl_kimai_time.pack(anchor="w", padx=15, pady=(0, 8))

        self.card_blocks = ctk.CTkFrame(stats_frame, corner_radius=10, height=70)
        self.card_blocks.pack(side="left", fill="both", expand=True, padx=(0, 10))
        ctk.CTkLabel(self.card_blocks, text="BLOCCHI CONSOLIDATI", font=ctk.CTkFont(size=10, weight="bold"), text_color=("gray40", "gray60")).pack(anchor="w", padx=15, pady=(8, 0))
        self.lbl_blocks_count = ctk.CTkLabel(self.card_blocks, text="0 intervalli", font=ctk.CTkFont(size=22, weight="bold"), text_color=("#3498db", "#3498db"))
        self.lbl_blocks_count.pack(anchor="w", padx=15, pady=(0, 8))

        self.card_unmatched = ctk.CTkFrame(stats_frame, corner_radius=10, height=70)
        self.card_unmatched.pack(side="left", fill="both", expand=True)
        ctk.CTkLabel(self.card_unmatched, text="NON RICONOSCIUTO", font=ctk.CTkFont(size=10, weight="bold"), text_color=("gray40", "gray60")).pack(anchor="w", padx=15, pady=(8, 0))
        self.lbl_unmatched_time = ctk.CTkLabel(self.card_unmatched, text="0m", font=ctk.CTkFont(size=22, weight="bold"), text_color=("#e67e22", "#e67e22"))
        self.lbl_unmatched_time.pack(anchor="w", padx=15, pady=(0, 8))

        # ---------------------------------------------------------------------
        # 3. AREA CONTENUTO PRINCIPALE (GIORNO vs SETTIMANA/MESE)
        # ---------------------------------------------------------------------
        self.content_frame = ctk.CTkFrame(self, fg_color="transparent")
        self.content_frame.pack(fill="both", expand=True, padx=20, pady=(4, 10))

        self.tabview = ctk.CTkTabview(self.content_frame, corner_radius=10)
        self.tabview.pack(fill="both", expand=True)

        self.tab_kimai = self.tabview.add(" 🕒 Intervalli pronti per Kimai ")
        self.tab_unmatched = self.tabview.add(" ❓ Attività non riconosciute ")

        self._build_matched_tab()
        self._build_unmatched_tab()

        self.period_frame = ctk.CTkFrame(self.content_frame, corner_radius=10)
        self._build_period_view()

        # ---------------------------------------------------------------------
        # 4. BOTTOM BAR
        # ---------------------------------------------------------------------
        bottom_frame = ctk.CTkFrame(self, corner_radius=0, height=65)
        bottom_frame.pack(fill="x", side="bottom")

        self.lbl_status = ctk.CTkLabel(
            bottom_frame,
            text="Pronto.",
            font=ctk.CTkFont(size=12),
            text_color=("gray30", "gray70")
        )
        self.lbl_status.pack(side="left", padx=(25, 10))

        lbl_version_badge = ctk.CTkLabel(
            bottom_frame,
            text=f"v{APP_VERSION}",
            font=ctk.CTkFont(size=11, weight="bold"),
            text_color=("gray50", "gray50")
        )
        lbl_version_badge.pack(side="left", padx=5)

        self.btn_send_kimai = ctk.CTkButton(
            bottom_frame,
            text="🚀 Manda a Kimai",
            font=ctk.CTkFont(size=14, weight="bold"),
            fg_color="#107c41",
            hover_color="#0e6b38",
            height=42,
            corner_radius=8,
            command=self._confirm_and_send
        )
        self.btn_send_kimai.pack(side="right", padx=25, pady=12)

    def _show_aw_warning_banner(self, show: bool):
        if show:
            self.aw_banner.pack(fill="x", side="top", before=self.header_frame)
        else:
            self.aw_banner.pack_forget()

    def _build_matched_tab(self):
        toolbar = ctk.CTkFrame(self.tab_kimai, height=34, fg_color="transparent")
        toolbar.pack(fill="x", padx=8, pady=(2, 6))

        self.btn_add_block = ctk.CTkButton(
            toolbar,
            text="+ Nuovo intervallo",
            width=140,
            height=28,
            fg_color="#107c41",
            hover_color="#0e6b38",
            font=ctk.CTkFont(size=12, weight="bold"),
            command=self._open_new_block_dialog
        )
        self.btn_add_block.pack(side="left", padx=(2, 12))

        ctk.CTkLabel(
            toolbar,
            text="Usa ✎ per modificare o 🗑 per eliminare un intervallo.",
            font=ctk.CTkFont(size=11, slant="italic"),
            text_color=("gray45", "gray60")
        ).pack(side="left", padx=4)

        hdr = ctk.CTkFrame(self.tab_kimai, height=30, fg_color="transparent")
        hdr.pack(fill="x", padx=10, pady=(2, 6))

        ctk.CTkLabel(hdr, text="AZIONI", width=80, anchor="w", font=ctk.CTkFont(size=11, weight="bold"), text_color=("gray40", "gray60")).pack(side="left")
        ctk.CTkLabel(hdr, text="ORARIO", width=125, anchor="w", font=ctk.CTkFont(size=11, weight="bold"), text_color=("gray40", "gray60")).pack(side="left")
        ctk.CTkLabel(hdr, text="DURATA", width=85, anchor="w", font=ctk.CTkFont(size=11, weight="bold"), text_color=("gray40", "gray60")).pack(side="left")
        ctk.CTkLabel(hdr, text="CLIENTE", width=160, anchor="w", font=ctk.CTkFont(size=11, weight="bold"), text_color=("gray40", "gray60")).pack(side="left")
        ctk.CTkLabel(hdr, text="PROGETTO", width=200, anchor="w", font=ctk.CTkFont(size=11, weight="bold"), text_color=("gray40", "gray60")).pack(side="left")
        ctk.CTkLabel(hdr, text="ATTIVITÀ", width=105, anchor="w", font=ctk.CTkFont(size=11, weight="bold"), text_color=("gray40", "gray60")).pack(side="left")
        ctk.CTkLabel(hdr, text="FINESTRE CAMPIONATE", anchor="w", font=ctk.CTkFont(size=11, weight="bold"), text_color=("gray40", "gray60")).pack(side="left", fill="x", expand=True)

        self.scroll_matched = ctk.CTkScrollableFrame(self.tab_kimai, corner_radius=8)
        self.scroll_matched.pack(fill="both", expand=True, padx=5, pady=(0, 5))

    def _build_unmatched_tab(self):
        hdr = ctk.CTkFrame(self.tab_unmatched, height=30, fg_color="transparent")
        hdr.pack(fill="x", padx=10, pady=(2, 6))

        ctk.CTkLabel(hdr, text="ORARIO", width=125, anchor="w", font=ctk.CTkFont(size=11, weight="bold"), text_color=("gray40", "gray60")).pack(side="left")
        ctk.CTkLabel(hdr, text="DURATA", width=85, anchor="w", font=ctk.CTkFont(size=11, weight="bold"), text_color=("gray40", "gray60")).pack(side="left")
        ctk.CTkLabel(hdr, text="APPLICAZIONI", width=230, anchor="w", font=ctk.CTkFont(size=11, weight="bold"), text_color=("gray40", "gray60")).pack(side="left")
        ctk.CTkLabel(hdr, text="TITOLI FINESTRE", anchor="w", font=ctk.CTkFont(size=11, weight="bold"), text_color=("gray40", "gray60")).pack(side="left", fill="x", expand=True)

        self.scroll_unmatched = ctk.CTkScrollableFrame(self.tab_unmatched, corner_radius=8)
        self.scroll_unmatched.pack(fill="both", expand=True, padx=5, pady=(0, 5))

    def _build_period_view(self):
        self.month_range_frame = ctk.CTkFrame(self.period_frame, height=38, fg_color=("gray88", "#1e2228"), corner_radius=8)

        ctk.CTkLabel(
            self.month_range_frame,
            text="Intervallo Da / A:",
            font=ctk.CTkFont(size=11, weight="bold"),
            text_color=("gray30", "gray70")
        ).pack(side="left", padx=(12, 8), pady=6)

        ctk.CTkLabel(self.month_range_frame, text="Da:", font=ctk.CTkFont(size=11)).pack(side="left", padx=(0, 4))
        self.var_range_from = tk.StringVar()
        self.entry_range_from = ctk.CTkEntry(
            self.month_range_frame,
            textvariable=self.var_range_from,
            width=108,
            height=28,
            font=ctk.CTkFont(size=11, weight="bold"),
            justify="center"
        )
        self.entry_range_from.pack(side="left", padx=(0, 2), pady=5)
        self.entry_range_from.bind("<Return>", lambda e: self._apply_custom_month_range())
        self.var_range_from.trace_add("write", lambda *_: self._on_range_from_changed())

        ctk.CTkButton(
            self.month_range_frame,
            text="📅",
            width=30,
            height=28,
            fg_color=("gray80", "gray28"),
            text_color=("gray10", "gray90"),
            hover_color=("gray72", "gray36"),
            command=self._open_range_from_calendar
        ).pack(side="left", padx=(0, 10), pady=5)

        ctk.CTkLabel(self.month_range_frame, text="A:", font=ctk.CTkFont(size=11)).pack(side="left", padx=(0, 4))
        self.var_range_to = tk.StringVar()
        self.entry_range_to = ctk.CTkEntry(
            self.month_range_frame,
            textvariable=self.var_range_to,
            width=108,
            height=28,
            font=ctk.CTkFont(size=11, weight="bold"),
            justify="center"
        )
        self.entry_range_to.pack(side="left", padx=(0, 2), pady=5)
        self.entry_range_to.bind("<Return>", lambda e: self._apply_custom_month_range())

        ctk.CTkButton(
            self.month_range_frame,
            text="📅",
            width=30,
            height=28,
            fg_color=("gray80", "gray28"),
            text_color=("gray10", "gray90"),
            hover_color=("gray72", "gray36"),
            command=self._open_range_to_calendar
        ).pack(side="left", padx=(0, 10), pady=5)

        self.btn_apply_range = ctk.CTkButton(
            self.month_range_frame,
            text="Applica",
            width=76,
            height=28,
            fg_color=("#1f6aa5", "#1f6aa5"),
            font=ctk.CTkFont(size=11, weight="bold"),
            command=self._apply_custom_month_range
        )
        self.btn_apply_range.pack(side="left", padx=(0, 10), pady=5)

        ctk.CTkLabel(
            self.month_range_frame,
            text="(imposta automaticamente \"A\" a +30 giorni da \"Da\")",
            font=ctk.CTkFont(size=10, slant="italic"),
            text_color=("gray45", "gray60")
        ).pack(side="left", padx=(0, 8))

        self.period_toolbar = ctk.CTkFrame(self.period_frame, height=38, fg_color="transparent")
        self.period_toolbar.pack(fill="x", padx=12, pady=(10, 6))
        toolbar = self.period_toolbar

        self.chk_show_empty = ctk.CTkCheckBox(
            toolbar,
            text="Mostra giorni vuoti",
            variable=self.var_show_empty_days,
            font=ctk.CTkFont(size=12),
            command=self._refresh_period_grid_view
        )
        self.chk_show_empty.pack(side="left", padx=(2, 16))

        ctk.CTkButton(
            toolbar,
            text="Seleziona tutti",
            width=115,
            height=28,
            fg_color=("gray82", "gray28"),
            text_color=("gray10", "gray90"),
            hover_color=("gray75", "gray36"),
            font=ctk.CTkFont(size=11, weight="bold"),
            command=lambda: self._set_all_period_days_selected(True)
        ).pack(side="left", padx=(0, 6))

        ctk.CTkButton(
            toolbar,
            text="Deseleziona tutti",
            width=125,
            height=28,
            fg_color=("gray82", "gray28"),
            text_color=("gray10", "gray90"),
            hover_color=("gray75", "gray36"),
            font=ctk.CTkFont(size=11, weight="bold"),
            command=lambda: self._set_all_period_days_selected(False)
        ).pack(side="left", padx=(0, 12))

        self.lbl_period_selection = ctk.CTkLabel(
            toolbar,
            text="",
            font=ctk.CTkFont(size=11, slant="italic"),
            text_color=("gray45", "gray60")
        )
        self.lbl_period_selection.pack(side="right", padx=6)

        hdr = ctk.CTkFrame(self.period_frame, height=28, fg_color="transparent")
        hdr.pack(fill="x", padx=14, pady=(2, 6))

        ctk.CTkLabel(hdr, text="INVIA", width=52, anchor="w", font=ctk.CTkFont(size=11, weight="bold"), text_color=("gray40", "gray60")).pack(side="left")
        ctk.CTkLabel(hdr, text="DETTAGLIO", width=130, anchor="w", font=ctk.CTkFont(size=11, weight="bold"), text_color=("gray40", "gray60")).pack(side="left")
        ctk.CTkLabel(hdr, text="GIORNO", width=160, anchor="w", font=ctk.CTkFont(size=11, weight="bold"), text_color=("gray40", "gray60")).pack(side="left")
        ctk.CTkLabel(hdr, text="TOTALE", width=85, anchor="w", font=ctk.CTkFont(size=11, weight="bold"), text_color=("gray40", "gray60")).pack(side="left")
        ctk.CTkLabel(hdr, text="BLOCCHI", width=85, anchor="w", font=ctk.CTkFont(size=11, weight="bold"), text_color=("gray40", "gray60")).pack(side="left")
        ctk.CTkLabel(hdr, text="PROGETTI E DURATE", anchor="w", font=ctk.CTkFont(size=11, weight="bold"), text_color=("gray40", "gray60")).pack(side="left", fill="x", expand=True)

        self.scroll_period = ctk.CTkScrollableFrame(self.period_frame, corner_radius=8)
        self.scroll_period.pack(fill="both", expand=True, padx=10, pady=(0, 10))

    def _open_settings(self):
        SettingsDialog(self, self._on_settings_saved)

    def _on_settings_saved(self, new_settings: Dict[str, Any]):
        self.settings = new_settings
        self.config = load_config()
        self._init_kimai_client()
        self.load_current_period()

    def _on_theme_change(self, mode: str):
        theme = "dark" if "Dark" in mode else "light"
        ctk.set_appearance_mode(theme)
        self.settings["theme"] = theme
        save_settings(self.settings)

    def _retry_aw_connection(self):
        aw_online = check_activitywatcher_online(self.settings.get("aw_url", "http://localhost:5600/api/0"))
        if aw_online:
            self._show_aw_warning_banner(False)
            self._set_status("ActivityWatcher connesso!")
            self.load_current_period()
        else:
            messagebox.showwarning(
                "Ancora Non Raggiungibile",
                "ActivityWatcher continua a non rispondere su localhost:5600.\n"
                "Assicurati che sia avviato in background o scaricalo dal sito ufficiale."
            )

    def _initial_load(self):
        def worker():
            self._set_status("Inizializzazione Kimai e ActivityWatcher...")
            kimai_ok = False
            aw_ok = False

            # Test Kimai
            if self.kimai_client:
                try:
                    self.kimai_client.test_connection()
                    customers = self.kimai_client.get_customers()
                    projects = self.kimai_client.get_projects()
                    activities = self.kimai_client.get_activities()

                    self.projects_cache = {
                        p["id"]: {
                            "name": p["name"],
                            "customer": customers.get(p.get("customer"), "")
                        } for p in projects
                    }
                    self.activities_raw_cache = activities
                    self.activities_cache = {a["id"]: a["name"] for a in activities}
                    kimai_ok = True
                except Exception as e:
                    print(f"Kimai error: {e}")

            # Test AW
            aw_url = self.settings.get("aw_url", "http://localhost:5600/api/0")
            aw_ok = check_activitywatcher_online(aw_url)

            if not aw_ok:
                self.msg_queue.put(("aw_offline", None))
            else:
                self.msg_queue.put(("aw_online", None))

            status_str = f"Kimai: {'✓ Online' if kimai_ok else '✗ Offline'}  |  AW: {'✓ Online' if aw_ok else '✗ Non attivo'}"
            self.msg_queue.put(("server_status", status_str))
            self.msg_queue.put(("initial_loaded", None))

        threading.Thread(target=worker, daemon=True).start()

    def _has_any_manual_changes(self) -> bool:
        if self.view_mode == "day":
            return self.has_manual_changes
        return any(d.get("has_manual_changes", False) for d in self.period_days_data.values())

    def _confirm_discard_manual_changes(self) -> bool:
        if not self._has_any_manual_changes():
            return True
        scope = "questa data" if self.view_mode == "day" else "questo periodo"
        return messagebox.askyesno(
            "Modifiche manuali non inviate",
            f"Hai creato, modificato o eliminato intervalli per {scope}.\n\n"
            f"Continuando perderai le modifiche manuali non ancora inviate a Kimai.\n"
            f"Vuoi continuare?",
            icon="warning"
        )

    def _get_active_period_dates(self) -> List[date]:
        if self.view_mode == "month" and self.custom_range_active:
            return get_period_dates(self.view_mode, self.current_date, self.range_start, self.range_end)
        return get_period_dates(self.view_mode, self.current_date)

    def _get_active_period_label(self) -> str:
        if self.view_mode == "month" and self.custom_range_active:
            return format_period_label(self.view_mode, self.current_date, self.range_start, self.range_end)
        return format_period_label(self.view_mode, self.current_date)

    def _sync_month_range_inputs_from_current_period(self):
        days = self._get_active_period_dates()
        if not days:
            return
        self._updating_range_inputs = True
        try:
            self.var_range_from.set(days[0].strftime("%Y-%m-%d"))
            self.var_range_to.set(days[-1].strftime("%Y-%m-%d"))
        finally:
            self._updating_range_inputs = False

    def _on_range_from_changed(self):
        if self._updating_range_inputs:
            return
        raw_from = self.var_range_from.get().strip()
        try:
            d_from = datetime.strptime(raw_from, "%Y-%m-%d").date()
        except ValueError:
            return
        self._updating_range_inputs = True
        try:
            self.var_range_to.set((d_from + timedelta(days=30)).strftime("%Y-%m-%d"))
        finally:
            self._updating_range_inputs = False

    def _open_range_from_calendar(self):
        try:
            initial = datetime.strptime(self.var_range_from.get().strip(), "%Y-%m-%d").date()
        except ValueError:
            initial = self.current_date

        def on_pick(d: date):
            self._updating_range_inputs = True
            try:
                self.var_range_from.set(d.strftime("%Y-%m-%d"))
                self.var_range_to.set((d + timedelta(days=30)).strftime("%Y-%m-%d"))
            finally:
                self._updating_range_inputs = False

        ModernCalendarDialog(self, initial, on_pick)

    def _open_range_to_calendar(self):
        try:
            initial = datetime.strptime(self.var_range_to.get().strip(), "%Y-%m-%d").date()
        except ValueError:
            initial = self.current_date

        def on_pick(d: date):
            self._updating_range_inputs = True
            try:
                self.var_range_to.set(d.strftime("%Y-%m-%d"))
            finally:
                self._updating_range_inputs = False

        ModernCalendarDialog(self, initial, on_pick)

    def _apply_custom_month_range(self):
        if self.is_loading:
            return
        try:
            d_from = datetime.strptime(self.var_range_from.get().strip(), "%Y-%m-%d").date()
            d_to = datetime.strptime(self.var_range_to.get().strip(), "%Y-%m-%d").date()
        except ValueError:
            messagebox.showerror("Errore Date", "Usa il formato YYYY-MM-DD per entrambi i campi Da e A (es. 2026-11-15).")
            return
        if d_to < d_from:
            messagebox.showerror("Intervallo non valido", "La data \"A\" deve essere uguale o successiva alla data \"Da\".")
            return
        if not self._confirm_discard_manual_changes():
            self._sync_month_range_inputs_from_current_period()
            return
        self.custom_range_active = True
        self.range_start = d_from
        self.range_end = d_to
        self.current_date = d_from
        self._update_navigation_ui()
        self.load_current_period()

    def _update_navigation_ui(self):
        if self.view_mode == "day":
            self.btn_prev.configure(text="◀ Ieri")
            self.btn_next.configure(text="Domani ▶")
            self.btn_today.configure(text="Oggi")
            self.btn_send_kimai.configure(text="🚀 Manda a Kimai")
            self.var_date.set(self.current_date.strftime("%Y-%m-%d"))
            self.lbl_period_range.pack_forget()
            self.entry_date.pack(side="left")
            self.month_range_frame.pack_forget()
            self.period_frame.pack_forget()
            self.tabview.pack(fill="both", expand=True)
        else:
            if self.view_mode == "week":
                self.btn_prev.configure(text="◀ Sett. prec.")
                self.btn_next.configure(text="Sett. succ. ▶")
                self.btn_today.configure(text="Questa sett.")
                self.btn_send_kimai.configure(text="🚀 Manda Settimana a Kimai")
                self.month_range_frame.pack_forget()
            else:
                self.btn_prev.configure(text="◀ Mese prec.")
                self.btn_next.configure(text="Mese succ. ▶")
                self.btn_today.configure(text="Questo mese")
                self.btn_send_kimai.configure(
                    text="🚀 Manda Periodo a Kimai" if self.custom_range_active else "🚀 Manda Mese a Kimai"
                )
                self._sync_month_range_inputs_from_current_period()
                self.month_range_frame.pack(fill="x", padx=12, pady=(10, 0), before=self.period_toolbar)
            self.lbl_period_range.configure(text=self._get_active_period_label())
            self.entry_date.pack_forget()
            self.lbl_period_range.pack(side="left")
            self.tabview.pack_forget()
            self.period_frame.pack(fill="both", expand=True)

    def _on_mode_change(self, selected_label: str):
        mode_map = {"Giorno": "day", "Settimana": "week", "Mese": "month"}
        new_mode = mode_map.get(selected_label, "day")
        if new_mode == self.view_mode:
            return
        if not self._confirm_discard_manual_changes():
            reverse_map = {"day": "Giorno", "week": "Settimana", "month": "Mese"}
            self.mode_switch.set(reverse_map[self.view_mode])
            return
        self.view_mode = new_mode
        self.custom_range_active = False
        self.range_start = None
        self.range_end = None
        self.has_manual_changes = False
        self.period_days_data = {}
        self._update_navigation_ui()
        self.load_current_period()

    def _on_refresh_clicked(self):
        if not self._confirm_discard_manual_changes():
            return
        self.load_current_period()

    def _on_prev_period(self):
        if not self._confirm_discard_manual_changes():
            return
        self.custom_range_active = False
        self.range_start = None
        self.range_end = None
        if self.view_mode == "day":
            self.current_date -= timedelta(days=1)
        elif self.view_mode == "week":
            self.current_date -= timedelta(days=7)
        else:
            first_day = self.current_date.replace(day=1)
            prev_month_last = first_day - timedelta(days=1)
            self.current_date = prev_month_last.replace(day=1)
        self._update_navigation_ui()
        self.load_current_period()

    def _on_next_period(self):
        if not self._confirm_discard_manual_changes():
            return
        self.custom_range_active = False
        self.range_start = None
        self.range_end = None
        if self.view_mode == "day":
            self.current_date += timedelta(days=1)
        elif self.view_mode == "week":
            self.current_date += timedelta(days=7)
        else:
            days_in_month = calendar.monthrange(self.current_date.year, self.current_date.month)[1]
            self.current_date = self.current_date.replace(day=days_in_month) + timedelta(days=1)
        self._update_navigation_ui()
        self.load_current_period()

    def _on_today(self):
        if not self._confirm_discard_manual_changes():
            return
        self.custom_range_active = False
        self.range_start = None
        self.range_end = None
        self.current_date = date.today()
        self._update_navigation_ui()
        self.load_current_period()

    def _on_date_entered(self):
        text = self.var_date.get().strip()
        try:
            new_date = datetime.strptime(text, "%Y-%m-%d").date()
        except ValueError:
            messagebox.showerror("Errore Data", "Usa il formato YYYY-MM-DD (es. 2026-11-04).")
            return
        if not self._confirm_discard_manual_changes():
            self.var_date.set(self.current_date.strftime("%Y-%m-%d"))
            return
        self.custom_range_active = False
        self.range_start = None
        self.range_end = None
        self.current_date = new_date
        self._update_navigation_ui()
        self.load_current_period()

    def _open_calendar(self):
        ModernCalendarDialog(self, self.current_date, self._on_date_from_calendar)

    def _on_date_from_calendar(self, d: date):
        if not self._confirm_discard_manual_changes():
            return
        self.custom_range_active = False
        self.range_start = None
        self.range_end = None
        self.current_date = d
        self._update_navigation_ui()
        self.load_current_period()

    def _open_new_block_dialog(self):
        def on_save(dt_start: datetime, dt_end: datetime, project_id: int, activity_id: int, rule_name: str, description: str):
            duration = (dt_end - dt_start).total_seconds()
            new_block = TimesheetBlock(
                project_id=project_id,
                activity_id=activity_id,
                rule_name=rule_name,
                start=dt_start,
                end=dt_end,
                active_duration=duration,
                apps=set(),
                sample_titles=[],
                is_unmatched=False,
                is_manual=True,
                is_modified=False,
                custom_description=description
            )
            self.matched_blocks.append(new_block)
            self.matched_blocks.sort(key=lambda b: (b.start, b.end))
            self.has_manual_changes = True
            self._render_blocks(self.matched_blocks, self.unmatched_blocks, reset_manual=False)

        TimesheetBlockDialog(
            self,
            self.current_date,
            on_save=on_save,
            block=None,
            existing_blocks=self.matched_blocks
        )

    def _open_edit_block_dialog(self, idx: int):
        if idx < 0 or idx >= len(self.matched_blocks):
            return
        target_block = self.matched_blocks[idx]

        def on_save(dt_start: datetime, dt_end: datetime, project_id: int, activity_id: int, rule_name: str, description: str):
            target_block.start = dt_start
            target_block.end = dt_end
            target_block.project_id = project_id
            target_block.activity_id = activity_id
            target_block.rule_name = rule_name
            target_block.custom_description = description
            if target_block.is_manual:
                target_block.active_duration = target_block.total_span_seconds
            else:
                target_block.is_modified = True
            self.matched_blocks.sort(key=lambda b: (b.start, b.end))
            self.has_manual_changes = True
            self._render_blocks(self.matched_blocks, self.unmatched_blocks, reset_manual=False)

        TimesheetBlockDialog(
            self,
            self.current_date,
            on_save=on_save,
            block=target_block,
            existing_blocks=self.matched_blocks
        )

    def _delete_block(self, idx: int):
        if idx < 0 or idx >= len(self.matched_blocks):
            return
        b = self.matched_blocks[idx]
        proj_info = self.projects_cache.get(b.project_id, {})
        proj_name = proj_info.get("name") or b.rule_name
        confirm = messagebox.askyesno(
            "Elimina intervallo",
            f"Rimuovere questo intervallo dalla lista da inviare a Kimai?\n\n"
            f"• Orario: {b.start.strftime('%H:%M')} - {b.end.strftime('%H:%M')}\n"
            f"• Progetto: {proj_name}",
            icon="question"
        )
        if not confirm:
            return
        self.matched_blocks.pop(idx)
        self.has_manual_changes = True
        self._render_blocks(self.matched_blocks, self.unmatched_blocks, reset_manual=False)

    def _set_status(self, msg: str):
        self.msg_queue.put(("status", msg))

    def _set_nav_controls_state(self, state: str):
        self.btn_refresh.configure(state=state)
        self.btn_ai_analyze.configure(state=state)
        self.btn_apply_range.configure(state=state)
        self.btn_send_kimai.configure(state=state)
        self.btn_prev.configure(state=state)
        self.btn_next.configure(state=state)
        self.btn_cal.configure(state=state)
        self.btn_today.configure(state=state)
        self.mode_switch.configure(state=state)

    def _on_analyze_with_ai_clicked(self):
        if self.is_loading:
            return

        if not self.settings.get("llm_enabled", False):
            open_cfg = messagebox.askyesno(
                "AI locale disattivata",
                "L'analisi AI locale è disattivata.\n\n"
                "Abilitala da ⚙️ Impostazioni (sezione Assistente AI Locale - Ollama).\n"
                "Vuoi aprire le Impostazioni adesso?",
                icon="info"
            )
            if open_cfg:
                self._open_settings()
            return

        if self.view_mode == "day":
            blocks_by_date = {self.current_date: list(self.matched_blocks)}
            period_start = self.current_date
            period_end = self.current_date
            period_label = self.current_date.strftime("%d/%m/%Y")
        else:
            period_dates = self._get_active_period_dates()
            period_start = period_dates[0]
            period_end = period_dates[-1]
            period_label = self._get_active_period_label()
            blocks_by_date = {
                d: list(e["matched"])
                for d, e in self.period_days_data.items()
                if e.get("matched")
            }

        total_blocks = sum(len(v) for v in blocks_by_date.values())
        if total_blocks == 0:
            messagebox.showinfo(
                "Nessun intervallo da analizzare",
                "Non ci sono blocchi pronti per Kimai nel periodo selezionato."
            )
            return

        llm_url = self.settings.get("llm_base_url", "http://localhost:11434")
        llm_model = self.settings.get("llm_model", "gemma4:e4b")
        llm_num_ctx = int(self.settings.get("llm_num_ctx", 4096) or 4096)

        self.is_loading = True
        self._set_nav_controls_state("disabled")
        self._set_status(f"Avvio analisi AI con {llm_model}...")

        view_mode_snapshot = self.view_mode

        def ai_worker():
            try:
                provider = OllamaProvider(base_url=llm_url, model=llm_model, num_ctx=llm_num_ctx)
                ok, msg, _ = provider.test_connection()
                if not ok:
                    self.msg_queue.put(("error", msg))
                    return

                result, block_registry = analyze_period_with_llm(
                    provider=provider,
                    kimai_client=self.kimai_client,
                    view_mode=view_mode_snapshot,
                    period_start=period_start,
                    period_end=period_end,
                    blocks_by_date=blocks_by_date,
                    projects_cache=self.projects_cache,
                    activities_cache=self.activities_cache,
                    activities_raw_cache=self.activities_raw_cache,
                    on_status=self._set_status
                )
                self.msg_queue.put(("ai_analysis_complete", (result, block_registry, period_label, llm_model)))
            except Exception as e:
                self.msg_queue.put(("error", f"Errore durante l'analisi AI:\n{e}"))
            finally:
                self.msg_queue.put(("finish_loading", None))

        threading.Thread(target=ai_worker, daemon=True).start()

    def _on_ai_analysis_complete(
        self,
        result: AiAnalysisResult,
        block_registry: Dict[int, tuple[date, TimesheetBlock]],
        period_label: str,
        model_name: str
    ):
        self._set_status(f"Analisi AI completata: {len(result.suggestions)} proposte trovate.")

        def on_apply(selected_suggestions: List[AiSuggestion]):
            self._apply_ai_suggestions(selected_suggestions, block_registry)

        AiReviewDialog(
            self,
            result=result,
            period_label=period_label,
            model_name=model_name,
            on_apply=on_apply
        )

    def _apply_ai_suggestions(
        self,
        suggestions: List[AiSuggestion],
        block_registry: Dict[int, tuple[date, TimesheetBlock]]
    ):
        used_ids = set()
        applied = 0
        skipped_conflicts = 0
        touched_dates = set()

        def get_day_list(d: date) -> Optional[List[TimesheetBlock]]:
            if self.view_mode == "day":
                return self.matched_blocks if d == self.current_date else None
            entry = self.period_days_data.get(d)
            return entry["matched"] if entry is not None else None

        for s in suggestions:
            if any(tid in used_ids for tid in s.target_block_ids):
                skipped_conflicts += 1
                continue

            day_list = get_day_list(s.target_date)
            if day_list is None:
                skipped_conflicts += 1
                continue

            targets = [block_registry[tid][1] for tid in s.target_block_ids if tid in block_registry]
            if any(t not in day_list for t in targets):
                skipped_conflicts += 1
                continue

            if s.action == "delete_block":
                day_list.remove(targets[0])
                applied += 1
            elif s.action == "update_time":
                b = targets[0]
                b.start = s.proposed_start
                b.end = s.proposed_end
                if b.is_manual:
                    b.active_duration = b.total_span_seconds
                else:
                    b.is_modified = True
                applied += 1
            elif s.action == "change_project_activity":
                b = targets[0]
                b.project_id = s.proposed_project_id
                b.activity_id = s.proposed_activity_id
                p_info = self.projects_cache.get(b.project_id, {})
                b.rule_name = p_info.get("name") or b.rule_name
                b.is_modified = True
                applied += 1
            elif s.action == "merge_blocks":
                merged_apps = set()
                merged_titles = []
                total_active = 0.0
                for t in sorted(targets, key=lambda x: (x.start, x.end)):
                    merged_apps.update(t.apps)
                    total_active += t.active_duration
                    for title in t.sample_titles:
                        if title not in merged_titles and len(merged_titles) < 6:
                            merged_titles.append(title)
                    day_list.remove(t)
                p_info = self.projects_cache.get(s.proposed_project_id, {})
                merged_block = TimesheetBlock(
                    project_id=s.proposed_project_id,
                    activity_id=s.proposed_activity_id,
                    rule_name=p_info.get("name") or targets[0].rule_name,
                    start=s.proposed_start,
                    end=s.proposed_end,
                    active_duration=total_active,
                    apps=merged_apps,
                    sample_titles=merged_titles,
                    is_unmatched=False,
                    is_manual=False,
                    is_modified=True,
                    custom_description=s.proposed_description
                )
                day_list.append(merged_block)
                applied += 1
            else:
                skipped_conflicts += 1
                continue

            used_ids.update(s.target_block_ids)
            touched_dates.add(s.target_date)
            day_list.sort(key=lambda b: (b.start, b.end))

        if self.view_mode == "day":
            if applied > 0:
                self.has_manual_changes = True
            self._render_blocks(self.matched_blocks, self.unmatched_blocks, reset_manual=False)
        else:
            for d in touched_dates:
                entry = self.period_days_data.get(d)
                if entry is not None:
                    entry["has_manual_changes"] = True
                    entry["selected"] = len(entry["matched"]) > 0
            self._refresh_period_grid_view()

        msg = f"Applicate {applied} proposte AI in anteprima."
        if skipped_conflicts:
            msg += f" ({skipped_conflicts} saltate per conflitto su blocchi già modificati.)"
        self._set_status(msg)
        messagebox.showinfo(
            "Proposte applicate",
            f"✓ {msg}\n\nControlla e revisiona gli intervalli prima di premere \"Manda a Kimai\"."
        )

    def _classify_and_merge_raw_events(
        self,
        raw_events: List[Dict[str, Any]],
        classifier: EventClassifier,
        merger: IntervalMerger
    ) -> tuple[List[TimesheetBlock], List[TimesheetBlock]]:
        if not raw_events:
            return [], []
        classified_events: List[ClassifiedEvent] = []
        for ev in raw_events:
            ts = datetime.fromisoformat(ev["timestamp"]).astimezone()
            dur = float(ev.get("duration", 0.0))
            data = ev.get("data", {})
            classified = classifier.classify(data.get("app", ""), data.get("title", ""), ts, dur)
            classified_events.append(classified)
        blocks = merger.merge_events(classified_events)
        matched = [b for b in blocks if not b.is_unmatched]
        unmatched = [b for b in blocks if b.is_unmatched]
        return matched, unmatched

    def load_current_period(self):
        if self.view_mode == "day":
            self.load_day_data()
        else:
            self.load_period_data()

    def load_day_data(self):
        if self.is_loading:
            return

        self.is_loading = True
        self._load_request_id += 1
        req_id = self._load_request_id
        self._set_nav_controls_state("disabled")
        self._set_status(f"Estrazione attività per {self.current_date.strftime('%d/%m/%Y')}...")

        target = self.current_date

        def worker():
            try:
                aw_url = self.settings.get("aw_url", "http://localhost:5600/api/0")
                aw = ActivityWatcherClient(aw_url)

                start_dt = datetime.combine(target, time.min).astimezone()
                end_dt = datetime.combine(target, time.max).astimezone()

                raw_events = aw.query_active_window_events(start_dt, end_dt)
                classifier = EventClassifier(self.config)
                merger = IntervalMerger(self.config)
                matched, unmatched = self._classify_and_merge_raw_events(raw_events, classifier, merger)

                self.msg_queue.put(("blocks", (req_id, matched, unmatched)))
            except Exception as e:
                self.msg_queue.put(("blocks", (req_id, [], [])))
                self.msg_queue.put(("error", f"Errore estrazione:\n{e}"))
            finally:
                self.msg_queue.put(("finish_loading", None))

        threading.Thread(target=worker, daemon=True).start()

    def load_period_data(self):
        if self.is_loading:
            return

        self.is_loading = True
        self._load_request_id += 1
        req_id = self._load_request_id
        self._set_nav_controls_state("disabled")

        mode = self.view_mode
        dates = self._get_active_period_dates()
        period_label = self._get_active_period_label()
        self._set_status(f"Estrazione periodo {period_label} (0/{len(dates)})...")

        def worker():
            period_data: Dict[date, Dict[str, Any]] = {}
            try:
                aw_url = self.settings.get("aw_url", "http://localhost:5600/api/0")
                aw = ActivityWatcherClient(aw_url)

                def on_progress(idx: int, total: int, d: date):
                    self._set_status(f"Caricamento {period_label}: {idx}/{total} ({d.strftime('%d/%m')})...")

                events_by_day = aw.query_active_window_events_for_dates(dates, on_progress=on_progress)
                classifier = EventClassifier(self.config)
                merger = IntervalMerger(self.config)

                for d in dates:
                    matched, unmatched = self._classify_and_merge_raw_events(
                        events_by_day.get(d, []),
                        classifier,
                        merger
                    )
                    period_data[d] = {
                        "matched": matched,
                        "unmatched": unmatched,
                        "selected": len(matched) > 0,
                        "has_manual_changes": False
                    }

                self.msg_queue.put(("period_data", (req_id, period_data)))
            except Exception as e:
                for d in dates:
                    period_data[d] = {
                        "matched": [],
                        "unmatched": [],
                        "selected": False,
                        "has_manual_changes": False
                    }
                self.msg_queue.put(("period_data", (req_id, period_data)))
                self.msg_queue.put(("error", f"Errore estrazione periodo:\n{e}"))
            finally:
                self.msg_queue.put(("finish_loading", None))

        threading.Thread(target=worker, daemon=True).start()

    def _finish_loading(self):
        self.is_loading = False
        self._set_nav_controls_state("normal")

    def _summarize_day_projects(self, matched: List[TimesheetBlock]) -> str:
        if not matched:
            return ""
        totals: Dict[str, float] = {}
        for b in matched:
            proj_info = self.projects_cache.get(b.project_id, {})
            proj_name = proj_info.get("name") or b.rule_name
            totals[proj_name] = totals.get(proj_name, 0.0) + b.total_span_seconds
        ordered = sorted(totals.items(), key=lambda x: x[1], reverse=True)
        return "  •  ".join(f"{name}: {format_duration(secs)}" for name, secs in ordered)

    def _render_period_grid(self, period_days_data: Dict[date, Dict[str, Any]], reset_manual: bool = True):
        self.period_days_data = period_days_data
        if reset_manual:
            self.has_manual_changes = False
        self._refresh_period_grid_view()

    def _refresh_period_grid_view(self):
        for w in self.scroll_period.winfo_children():
            w.destroy()
        self.day_check_vars = {}

        show_empty = self.var_show_empty_days.get()
        sorted_dates = sorted(self.period_days_data.keys())
        today = date.today()
        visible_count = 0

        for d in sorted_dates:
            day_entry = self.period_days_data[d]
            matched: List[TimesheetBlock] = day_entry["matched"]
            unmatched: List[TimesheetBlock] = day_entry["unmatched"]
            has_activity = len(matched) > 0 or len(unmatched) > 0

            if not show_empty and not has_activity:
                continue

            visible_count += 1
            day_total_secs = sum(b.total_span_seconds for b in matched)
            unmatched_secs = sum(b.total_span_seconds for b in unmatched)
            is_modified = day_entry.get("has_manual_changes", False)

            var_sel = tk.BooleanVar(value=day_entry.get("selected", False) and len(matched) > 0)
            self.day_check_vars[d] = var_sel

            row = ctk.CTkFrame(self.scroll_period, corner_radius=8, fg_color=("gray92", "#23272d"), height=46)
            row.pack(fill="x", pady=3, padx=2)

            chk = ctk.CTkCheckBox(
                row,
                text="",
                width=28,
                variable=var_sel,
                state="normal" if matched else "disabled",
                command=lambda day=d, v=var_sel: self._on_day_selection_toggled(day, v.get())
            )
            chk.pack(side="left", padx=(10, 14), pady=8)

            ctk.CTkButton(
                row,
                text="🔍 Vedi dettaglio",
                width=118,
                height=28,
                fg_color=("#1f6aa5", "#1f6aa5"),
                hover_color=("#165485", "#165485"),
                font=ctk.CTkFont(size=11, weight="bold"),
                command=lambda day=d: self._open_day_detail(day)
            ).pack(side="left", padx=(0, 12), pady=6)

            day_text = f"{WEEKDAY_SHORT_IT[d.weekday()]} {d.strftime('%d/%m/%Y')}"
            if is_modified:
                day_text += " *"
            badge_fg = ("#fef3c7", "#78350f") if is_modified else (("#dbeafe", "#1e3a8a") if d == today else ("gray82", "#323842"))
            badge_txt = ("#92400e", "#fde68a") if is_modified else (("#1e40af", "#93c5fd") if d == today else ("gray15", "gray90"))

            ctk.CTkLabel(
                row,
                text=day_text,
                width=145,
                font=ctk.CTkFont(size=12, weight="bold"),
                fg_color=badge_fg,
                text_color=badge_txt,
                corner_radius=6
            ).pack(side="left", padx=(0, 14), pady=6)

            ctk.CTkLabel(
                row,
                text=format_duration(day_total_secs) if day_total_secs > 0 else "0m",
                width=75,
                anchor="w",
                font=ctk.CTkFont(size=12, weight="bold"),
                text_color=("#16a34a", "#4ade80") if day_total_secs > 0 else ("gray50", "gray55")
            ).pack(side="left", padx=(0, 10))

            ctk.CTkLabel(
                row,
                text=f"{len(matched)} blocchi",
                width=75,
                anchor="w",
                font=ctk.CTkFont(size=11, weight="bold"),
                text_color=("#3498db", "#60a5fa") if matched else ("gray50", "gray55")
            ).pack(side="left", padx=(0, 10))

            if matched:
                summary_text = self._summarize_day_projects(matched)
                if unmatched_secs > 0:
                    summary_text += f"  |  [Non ric.: {format_duration(unmatched_secs)}]"
                summary_color = ("gray20", "gray85")
            elif unmatched_secs > 0:
                summary_text = f"[Solo attività non riconosciute: {format_duration(unmatched_secs)}]"
                summary_color = ("#ea580c", "#fb923c")
            else:
                summary_text = "Nessuna attività registrata — clicca \"Vedi dettaglio\" per aggiungere intervalli."
                summary_color = ("gray50", "gray55")

            ctk.CTkLabel(
                row,
                text=summary_text,
                width=0,
                anchor="w",
                font=ctk.CTkFont(size=11),
                text_color=summary_color
            ).pack(side="left", fill="x", expand=True, padx=(0, 10))

        if visible_count == 0:
            ctk.CTkLabel(
                self.scroll_period,
                text="Nessun giorno con attività in questo periodo. Spunta \"Mostra giorni vuoti\" per aggiungere ore manualmente.",
                font=ctk.CTkFont(size=13, slant="italic"),
                text_color=("gray50", "gray60")
            ).pack(pady=40)

        self._update_period_metrics()

    def _on_day_selection_toggled(self, target_day: date, is_selected: bool):
        if target_day in self.period_days_data:
            self.period_days_data[target_day]["selected"] = is_selected
        self._update_period_metrics()

    def _set_all_period_days_selected(self, selected: bool):
        for d, entry in self.period_days_data.items():
            has_matched = len(entry["matched"]) > 0
            entry["selected"] = selected and has_matched
            if d in self.day_check_vars:
                self.day_check_vars[d].set(entry["selected"])
        self._update_period_metrics()

    def _update_period_metrics(self):
        selected_days = 0
        days_with_matched = 0
        total_blocks = 0
        total_kimai_secs = 0.0
        total_unmatched_secs = 0.0

        for entry in self.period_days_data.values():
            matched: List[TimesheetBlock] = entry["matched"]
            unmatched: List[TimesheetBlock] = entry["unmatched"]
            total_unmatched_secs += sum(b.total_span_seconds for b in unmatched)
            if matched:
                days_with_matched += 1
                if entry.get("selected", False):
                    selected_days += 1
                    total_blocks += len(matched)
                    total_kimai_secs += sum(b.total_span_seconds for b in matched)

        self.lbl_kimai_time.configure(text=format_duration(total_kimai_secs))
        self.lbl_blocks_count.configure(text=f"{total_blocks} blocchi ({selected_days}g)")
        self.lbl_unmatched_time.configure(text=format_duration(total_unmatched_secs))
        self.lbl_period_selection.configure(
            text=f"{selected_days} di {days_with_matched} giorni selezionati per l'invio batch"
        )
        period_label = self._get_active_period_label()
        self._set_status(
            f"Periodo {period_label}: {selected_days} giorni selezionati, {total_blocks} blocchi pronti per l'invio."
        )

    def _open_day_detail(self, target_day: date):
        entry = self.period_days_data.get(target_day)
        if not entry:
            return

        def on_day_changed(changed_day: date, updated_matched: List[TimesheetBlock]):
            day_entry = self.period_days_data[changed_day]
            day_entry["matched"] = updated_matched
            day_entry["has_manual_changes"] = True
            if updated_matched:
                day_entry["selected"] = True
            else:
                day_entry["selected"] = False
            self._refresh_period_grid_view()

        DayDetailDialog(
            self,
            target_date=target_day,
            matched_blocks=entry["matched"],
            unmatched_blocks=entry["unmatched"],
            on_change=on_day_changed
        )

    def _show_error(self, err_msg: str):
        self._set_status(f"Errore: {err_msg}")
        messagebox.showerror("Errore", err_msg)

    def _render_blocks(
        self,
        matched: List[TimesheetBlock],
        unmatched: List[TimesheetBlock],
        reset_manual: bool = True
    ):
        self.matched_blocks = matched
        self.unmatched_blocks = unmatched
        if reset_manual:
            self.has_manual_changes = False

        for w in self.scroll_matched.winfo_children():
            w.destroy()
        for w in self.scroll_unmatched.winfo_children():
            w.destroy()

        total_kimai_secs = 0.0
        total_unmatched_secs = 0.0

        if not matched:
            no_data = ctk.CTkLabel(
                self.scroll_matched,
                text="Nessun intervallo registrato per questa data. Usa \"+ Nuovo intervallo\" per aggiungerne uno.",
                font=ctk.CTkFont(size=13, slant="italic"),
                text_color=("gray50", "gray60")
            )
            no_data.pack(pady=40)
        else:
            for idx, b in enumerate(matched):
                total_kimai_secs += b.total_span_seconds
                proj_info = self.projects_cache.get(b.project_id, {})
                proj_name = proj_info.get("name") or b.rule_name
                cust_name = proj_info.get("customer", "-")
                act_name = self.activities_cache.get(b.activity_id, f"Attività #{b.activity_id}")

                time_span = f"{b.start.strftime('%H:%M')} - {b.end.strftime('%H:%M')}"
                dur_str = format_duration(b.total_span_seconds)
                if b.is_manual:
                    prefix = "[Manuale]"
                    raw_details = b.custom_description or ""
                elif b.is_modified:
                    prefix = f"[Modificato | Attivo: {format_duration(b.active_duration)}]"
                    if b.custom_description is not None:
                        raw_details = b.custom_description
                    else:
                        raw_details = " | ".join(b.sample_titles[:3]) if b.sample_titles else ", ".join(list(b.apps)[:2])
                else:
                    prefix = f"[Attivo: {format_duration(b.active_duration)}]"
                    raw_details = " | ".join(b.sample_titles[:3]) if b.sample_titles else ", ".join(list(b.apps)[:2])
                details = f"{prefix} {raw_details}".strip()

                badge_fg = ("#ede9fe", "#4c1d95") if b.is_manual else (("#fef3c7", "#78350f") if b.is_modified else ("#dbeafe", "#1e3a8a"))
                badge_text = ("#5b21b6", "#ddd6fe") if b.is_manual else (("#92400e", "#fde68a") if b.is_modified else ("#1e40af", "#93c5fd"))

                row = ctk.CTkFrame(self.scroll_matched, corner_radius=8, fg_color=("gray92", "#23272d"), height=46)
                row.pack(fill="x", pady=3, padx=2)

                btn_edit = ctk.CTkButton(
                    row,
                    text="✎",
                    width=32,
                    height=28,
                    fg_color=("gray80", "#323842"),
                    hover_color=("gray70", "#4b5563"),
                    text_color=("gray10", "gray90"),
                    command=lambda i=idx: self._open_edit_block_dialog(i)
                )
                btn_edit.pack(side="left", padx=(8, 4), pady=6)

                btn_delete = ctk.CTkButton(
                    row,
                    text="🗑",
                    width=32,
                    height=28,
                    fg_color=("#fee2e2", "#450a0a"),
                    hover_color=("#fecaca", "#7f1d1d"),
                    text_color=("#dc2626", "#fca5a5"),
                    command=lambda i=idx: self._delete_block(i)
                )
                btn_delete.pack(side="left", padx=(0, 10), pady=6)

                time_badge = ctk.CTkLabel(
                    row,
                    text=time_span,
                    width=115,
                    font=ctk.CTkFont(size=12, weight="bold"),
                    fg_color=badge_fg,
                    text_color=badge_text,
                    corner_radius=6
                )
                time_badge.pack(side="left", padx=(0, 10), pady=6)

                dur_lbl = ctk.CTkLabel(
                    row,
                    text=dur_str,
                    width=75,
                    anchor="w",
                    font=ctk.CTkFont(size=12, weight="bold"),
                    text_color=("#16a34a", "#4ade80")
                )
                dur_lbl.pack(side="left", padx=(0, 10))

                cust_lbl = ctk.CTkLabel(
                    row,
                    text=cust_name,
                    width=150,
                    anchor="w",
                    font=ctk.CTkFont(size=12, weight="bold")
                )
                cust_lbl.pack(side="left", padx=(0, 10))

                proj_lbl = ctk.CTkLabel(
                    row,
                    text=proj_name,
                    width=190,
                    anchor="w",
                    font=ctk.CTkFont(size=12)
                )
                proj_lbl.pack(side="left", padx=(0, 10))

                act_lbl = ctk.CTkLabel(
                    row,
                    text=act_name,
                    width=95,
                    font=ctk.CTkFont(size=11, weight="bold"),
                    fg_color=("gray82", "#323842"),
                    text_color=("gray20", "gray85"),
                    corner_radius=6
                )
                act_lbl.pack(side="left", padx=(0, 12), pady=6)

                det_lbl = ctk.CTkLabel(
                    row,
                    text=details,
                    width=0,
                    anchor="w",
                    font=ctk.CTkFont(size=11),
                    text_color=("gray40", "gray55")
                )
                det_lbl.pack(side="left", fill="x", expand=True, padx=(0, 10))

        if not unmatched:
            no_unmatched = ctk.CTkLabel(
                self.scroll_unmatched,
                text="Tutte le attività di questa data sono state riconosciute!",
                font=ctk.CTkFont(size=13, slant="italic"),
                text_color=("#16a34a", "#4ade80")
            )
            no_unmatched.pack(pady=40)
        else:
            for b in unmatched:
                total_unmatched_secs += b.total_span_seconds
                time_span = f"{b.start.strftime('%H:%M')} - {b.end.strftime('%H:%M')}"
                dur_str = format_duration(b.total_span_seconds)
                apps_str = ", ".join(list(b.apps)[:3])
                raw_titles = " | ".join(b.sample_titles[:3])
                titles_str = f"[Attivo: {format_duration(b.active_duration)}] {raw_titles}" if raw_titles else f"[Attivo: {format_duration(b.active_duration)}]"

                row = ctk.CTkFrame(self.scroll_unmatched, corner_radius=8, fg_color=("gray92", "#23272d"), height=46)
                row.pack(fill="x", pady=3, padx=2)

                time_badge = ctk.CTkLabel(
                    row,
                    text=time_span,
                    width=115,
                    font=ctk.CTkFont(size=12, weight="bold"),
                    fg_color=("gray80", "#3a3f4a"),
                    corner_radius=6
                )
                time_badge.pack(side="left", padx=(8, 10), pady=6)

                dur_lbl = ctk.CTkLabel(
                    row,
                    text=dur_str,
                    width=75,
                    anchor="w",
                    font=ctk.CTkFont(size=12, weight="bold"),
                    text_color=("#ea580c", "#fb923c")
                )
                dur_lbl.pack(side="left", padx=(0, 10))

                apps_lbl = ctk.CTkLabel(
                    row,
                    text=apps_str,
                    width=220,
                    anchor="w",
                    font=ctk.CTkFont(size=12, weight="bold")
                )
                apps_lbl.pack(side="left", padx=(0, 10))

                det_lbl = ctk.CTkLabel(
                    row,
                    text=titles_str,
                    anchor="w",
                    font=ctk.CTkFont(size=11),
                    text_color=("gray40", "gray55")
                )
                det_lbl.pack(side="left", fill="x", expand=True, padx=(0, 10))

        self.lbl_kimai_time.configure(text=format_duration(total_kimai_secs))
        self.lbl_blocks_count.configure(text=f"{len(matched)} blocchi")
        self.lbl_unmatched_time.configure(text=format_duration(total_unmatched_secs))
        self._set_status(f"Dati aggiornati al {self.current_date.strftime('%d/%m/%Y')}. {len(matched)} blocchi pronti per l'invio.")

    def _confirm_and_send(self):
        if not self.kimai_client:
            messagebox.showerror("Errore Kimai", "Configurazione Kimai non valida. Verifica in Impostazioni.")
            return

        if self.view_mode == "day":
            blocks_to_send = list(self.matched_blocks)
            if not blocks_to_send:
                messagebox.showinfo("Nessun dato", "Non ci sono intervalli da inviare per questa data.")
                return
            range_start = self.current_date
            range_end = self.current_date
            scope_desc = f"📅 Data: {self.current_date.strftime('%d/%m/%Y')}"
        else:
            selected_dates = sorted(
                d for d, e in self.period_days_data.items()
                if e.get("selected", False) and e.get("matched")
            )
            if not selected_dates:
                messagebox.showinfo(
                    "Nessun dato selezionato",
                    "Seleziona almeno un giorno con intervalli da inviare a Kimai."
                )
                return
            blocks_to_send = []
            for d in selected_dates:
                blocks_to_send.extend(self.period_days_data[d]["matched"])
            range_start = selected_dates[0]
            range_end = selected_dates[-1]
            period_label = self._get_active_period_label()
            scope_desc = f"📅 Periodo: {period_label} ({len(selected_dates)} giorni selezionati)"

        total_secs = sum(b.total_span_seconds for b in blocks_to_send)
        total_active = sum(b.active_duration for b in blocks_to_send)
        dur_text = f"{format_duration(total_secs)} (attivo: {format_duration(total_active)})"

        confirm = messagebox.askyesno(
            "Conferma invio a Kimai",
            f"Vuoi inviare {len(blocks_to_send)} blocchi di lavoro a Kimai?\n\n"
            f"{scope_desc}\n"
            f"⏱️ Tempo totale: {dur_text}\n\n"
            f"I record già presenti con lo stesso orario non verranno duplicati.",
            icon="question"
        )
        if not confirm:
            return

        self.is_loading = True
        self._set_nav_controls_state("disabled")
        self._set_status(f"Verifica timesheet esistenti su Kimai ({range_start.strftime('%d/%m')} - {range_end.strftime('%d/%m')})...")

        def sync_worker():
            try:
                start_dt = datetime.combine(range_start, time.min)
                end_dt = datetime.combine(range_end, time.max)
                existing = self.kimai_client.get_timesheets(start_dt, end_dt)
                tag = self.config.get("settings", {}).get("tag", "ki-talii")

                inserted = 0
                skipped = 0
                errors: List[str] = []
                total_count = len(blocks_to_send)

                for idx, b in enumerate(blocks_to_send, start=1):
                    self._set_status(f"Invio a Kimai: {idx}/{total_count} ({b.start.strftime('%d/%m %H:%M')})...")
                    is_dup = False
                    for ex in existing:
                        ex_begin = datetime.fromisoformat(ex["begin"]).astimezone()
                        if ex.get("project") == b.project_id:
                            if abs((ex_begin - b.start).total_seconds()) < 120:
                                is_dup = True
                                break

                    if is_dup:
                        skipped += 1
                        continue

                    if b.custom_description is not None:
                        desc = b.custom_description
                    elif b.sample_titles:
                        desc = "Finestre: " + "; ".join(b.sample_titles[:3])
                    else:
                        desc = ""

                    try:
                        self.kimai_client.create_timesheet(
                            begin=b.start,
                            end=b.end,
                            project_id=b.project_id,
                            activity_id=b.activity_id,
                            description=desc,
                            tags=tag
                        )
                        inserted += 1
                    except Exception as block_err:
                        errors.append(
                            f"{b.start.strftime('%d/%m %H:%M')}-{b.end.strftime('%H:%M')} {b.rule_name}: {block_err}"
                        )

                self.msg_queue.put(("sync_complete", (inserted, skipped, errors)))
            except Exception as e:
                self.msg_queue.put(("error", f"Errore durante l'invio a Kimai:\n{e}"))
            finally:
                self.msg_queue.put(("finish_loading", None))

        threading.Thread(target=sync_worker, daemon=True).start()

    def _on_sync_complete(self, inserted: int, skipped: int, errors: List[str]):
        if not errors:
            self.has_manual_changes = False
            for entry in self.period_days_data.values():
                if entry.get("selected", False):
                    entry["has_manual_changes"] = False
            if self.view_mode != "day":
                self._refresh_period_grid_view()

        summary_status = f"Completato: {inserted} inseriti, {skipped} già presenti"
        if errors:
            summary_status += f", {len(errors)} errori"
        self._set_status(summary_status + ".")

        body = (
            f"• Inseriti su Kimai: {inserted}\n"
            f"• Già presenti (ignorati): {skipped}"
        )
        if errors:
            preview_errors = "\n".join(f"  - {e}" for e in errors[:5])
            extra = f"\n  ... e altri {len(errors) - 5} errori." if len(errors) > 5 else ""
            messagebox.showwarning(
                "Sincronizzazione completata con errori",
                f"Operazione conclusa con alcuni errori.\n\n{body}\n• Errori: {len(errors)}\n\n{preview_errors}{extra}"
            )
        else:
            messagebox.showinfo(
                "Sincronizzazione completata",
                f"✓ Operazione conclusa con successo!\n\n{body}"
            )


def main():
    app = ModernAwToKimaiApp()
    app.mainloop()


if __name__ == "__main__":
    main()
