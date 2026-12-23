"""ReadPure — Lightweight Offline Document Reader (PDF, EPUB, Markdown, Text).

Fast, distraction-free native desktop reader with page navigation, zoom,
optional dark reading mode, text extraction, and auto-saved per-file study notes.
"""

from __future__ import annotations

import hashlib
import html
import json
import re
import tkinter as tk
import zipfile
from html.parser import HTMLParser
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from PIL import Image, ImageTk
from pypdf import PdfReader

APP_NAME = "ReadPure"
APP_VERSION = "1.0.0"
NOTES_PATH = Path.home() / ".readpure_notes.json"


class _HTMLTextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []
        self._skip = False

    def handle_starttag(self, tag: str, attrs) -> None:
        if tag in ("script", "style"):
            self._skip = True
        elif tag in ("p", "div", "br", "h1", "h2", "h3", "h4", "li"):
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style"):
            self._skip = False

    def handle_data(self, data: str) -> None:
        if not self._skip:
            self.parts.append(data)

    def get_text(self) -> str:
        raw = html.unescape("".join(self.parts))
        return re.sub(r"\n{3,}", "\n\n", raw).strip()


def extract_epub_chapters(epub_path: Path) -> list[tuple[str, str]]:
    """Read HTML/XHTML chapters from an EPUB archive using stdlib only."""
    chapters: list[tuple[str, str]] = []
    with zipfile.ZipFile(epub_path, "r") as zf:
        names = [n for n in sorted(zf.namelist()) if n.lower().endswith((".xhtml", ".html", ".htm"))]
        for idx, name in enumerate(names, start=1):
            raw = zf.read(name).decode("utf-8", errors="replace")
            parser = _HTMLTextExtractor()
            parser.feed(raw)
            txt = parser.get_text()
            if txt:
                chapters.append((f"Section {idx}", txt))
    return chapters


def load_notes_store(path: Path = NOTES_PATH) -> dict[str, str]:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def save_note_for_file(file_path: Path, text: str, store_path: Path = NOTES_PATH) -> None:
    store = load_notes_store(store_path)
    key = hashlib.sha256(str(file_path.resolve()).encode("utf-8")).hexdigest()[:16]
    store[key] = text
    store_path.write_text(json.dumps(store, indent=2), encoding="utf-8")


def get_note_for_file(file_path: Path, store_path: Path = NOTES_PATH) -> str:
    store = load_notes_store(store_path)
    key = hashlib.sha256(str(file_path.resolve()).encode("utf-8")).hexdigest()[:16]
    return store.get(key, "")


class ReadPureApp:
    BG = "#f3f3f3"

    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title(f"{APP_NAME} {APP_VERSION}")
        self.root.geometry("1040x700")
        self.root.minsize(760, 520)
        self.root.configure(bg=self.BG)

        self.current_file: Path | None = None
        self.doc_mode: str = ""  # "pdf" or "text"
        self.pdf_doc = None
        self.pdf_reader: PdfReader | None = None
        self.chapters: list[tuple[str, str]] = []
        self.page_index = 0
        self.total_pages = 0
        self.zoom = 1.35
        self.night_mode = False
        self.photo_ref = None
        self.notes_visible = True

        self._build_ui()

    def _build_ui(self) -> None:
        style = ttk.Style()
        try:
            style.theme_use("vista")
        except tk.TclError:
            style.theme_use("clam")

        # Classic menu bar
        menubar = tk.Menu(self.root)
        file_menu = tk.Menu(menubar, tearoff=0)
        file_menu.add_command(label="Open Document...", accelerator="Ctrl+O", command=self._open_file)
        file_menu.add_command(label="Export Extracted Text...", command=self._export_text)
        file_menu.add_separator()
        file_menu.add_command(label="Exit", command=self.root.destroy)
        menubar.add_cascade(label="File", menu=file_menu)

        view_menu = tk.Menu(menubar, tearoff=0)
        view_menu.add_command(label="Zoom In", accelerator="Ctrl++", command=lambda: self._adjust_zoom(0.2))
        view_menu.add_command(label="Zoom Out", accelerator="Ctrl+-", command=lambda: self._adjust_zoom(-0.2))
        view_menu.add_command(label="Toggle Night Reading Mode", command=self._toggle_night)
        view_menu.add_command(label="Toggle Notes Panel", command=self._toggle_notes)
        menubar.add_cascade(label="View", menu=view_menu)
        self.root.config(menu=menubar)

        # Clean toolbar
        tb = ttk.Frame(self.root, padding=(10, 6))
        tb.pack(fill="x")
        ttk.Button(tb, text="Open...", command=self._open_file).pack(side="left")
        ttk.Separator(tb, orient="vertical").pack(side="left", fill="y", padx=8)
        ttk.Button(tb, text="Prev", command=lambda: self._step_page(-1)).pack(side="left")
        self.page_var = tk.StringVar(value="0 / 0")
        ttk.Label(tb, textvariable=self.page_var, width=10, anchor="center").pack(side="left", padx=4)
        ttk.Button(tb, text="Next", command=lambda: self._step_page(1)).pack(side="left")

        ttk.Separator(tb, orient="vertical").pack(side="left", fill="y", padx=8)
        ttk.Button(tb, text="-", width=3, command=lambda: self._adjust_zoom(-0.2)).pack(side="left")
        ttk.Button(tb, text="+", width=3, command=lambda: self._adjust_zoom(0.2)).pack(side="left", padx=2)
        ttk.Button(tb, text="Night Mode", command=self._toggle_night).pack(side="left", padx=8)
        ttk.Button(tb, text="Notes", command=self._toggle_notes).pack(side="right")

        # Main split pane: Reader (left) + Notes (right)
        self.paned = ttk.Panedwindow(self.root, orient="horizontal")
        self.paned.pack(fill="both", expand=True, padx=8, pady=(0, 4))

        self.reader_frame = ttk.Frame(self.paned)
        self.paned.add(self.reader_frame, weight=4)

        # Canvas for PDF pages
        self.canvas = tk.Canvas(self.reader_frame, bg="#e5e7eb", highlightthickness=0)
        self.v_scroll = ttk.Scrollbar(self.reader_frame, orient="vertical", command=self.canvas.yview)
        self.h_scroll = ttk.Scrollbar(self.reader_frame, orient="horizontal", command=self.canvas.xview)
        self.canvas.configure(yscrollcommand=self.v_scroll.set, xscrollcommand=self.h_scroll.set)

        # Text view for EPUB / Markdown / TXT
        self.text_view = tk.Text(
            self.reader_frame, wrap="word", font=("Georgia", 12),
            bg="#ffffff", fg="#111827", relief="flat", padx=28, pady=20, state="disabled"
        )
        self.text_scroll = ttk.Scrollbar(self.reader_frame, orient="vertical", command=self.text_view.yview)
        self.text_view.configure(yscrollcommand=self.text_scroll.set)

        # Show welcome text initially
        self._show_text_widget()
        self._set_text_content("Open a PDF, EPUB, Markdown (.md), or Text (.txt) file using File -> Open Document (Ctrl+O).")

        # Right pane: Side-by-side Notes
        self.notes_frame = ttk.LabelFrame(self.paned, text="Document Notes (Auto-saved)", padding=6)
        self.paned.add(self.notes_frame, weight=1)
        self.notes_box = tk.Text(
            self.notes_frame, wrap="word", font=("Segoe UI", 9),
            bg="#ffffff", fg="#111827", relief="solid", borderwidth=1, width=28, padx=6, pady=6
        )
        self.notes_box.pack(fill="both", expand=True)
        self.notes_box.bind("<KeyRelease>", self._on_note_edit)

        self.status_var = tk.StringVar(value="Ready.")
        ttk.Label(self.root, textvariable=self.status_var, relief="sunken", anchor="w", padding=(10, 3)).pack(fill="x", side="bottom")

        self.root.bind("<Control-o>", lambda _e: self._open_file())
        self.root.bind("<Left>", lambda _e: self._step_page(-1))
        self.root.bind("<Right>", lambda _e: self._step_page(1))

    def _show_canvas_widget(self) -> None:
        self.text_view.pack_forget()
        self.text_scroll.pack_forget()
        self.h_scroll.pack(side="bottom", fill="x")
        self.v_scroll.pack(side="right", fill="y")
        self.canvas.pack(side="left", fill="both", expand=True)

    def _show_text_widget(self) -> None:
        self.canvas.pack_forget()
        self.v_scroll.pack_forget()
        self.h_scroll.pack_forget()
        self.text_scroll.pack(side="right", fill="y")
        self.text_view.pack(side="left", fill="both", expand=True)

    def _set_text_content(self, text: str) -> None:
        self.text_view.configure(state="normal")
        self.text_view.delete("1.0", "end")
        self.text_view.insert("1.0", text)
        self.text_view.configure(state="disabled")

    def _open_file(self) -> None:
        path_str = filedialog.askopenfilename(
            title="Open Document",
            filetypes=[("Documents", "*.pdf *.epub *.md *.txt"), ("All Files", "*.*")],
        )
        if not path_str:
            return
        path = Path(path_str)
        ext = path.suffix.lower()
        self.current_file = path
        self.page_index = 0

        if ext == ".pdf":
            try:
                import pypdfium2 as pdfium
                self.pdf_doc = pdfium.PdfDocument(str(path))
                self.pdf_reader = PdfReader(str(path))
                self.total_pages = len(self.pdf_doc)
                self.doc_mode = "pdf"
                self._show_canvas_widget()
                self._render_current()
            except ImportError:
                # Fallback to text-only PDF reading if pypdfium2 is not installed
                self.pdf_reader = PdfReader(str(path))
                self.chapters = [(f"Page {i + 1}", p.extract_text() or "(No text on this page)") for i, p in enumerate(self.pdf_reader.pages)]
                self.total_pages = len(self.chapters)
                self.doc_mode = "text"
                self._show_text_widget()
                self._render_current()
        elif ext == ".epub":
            self.chapters = extract_epub_chapters(path)
            self.total_pages = len(self.chapters)
            self.doc_mode = "text"
            self._show_text_widget()
            self._render_current()
        else:
            txt = path.read_text(encoding="utf-8", errors="replace")
            self.chapters = [(path.name, txt)]
            self.total_pages = 1
            self.doc_mode = "text"
            self._show_text_widget()
            self._render_current()

        self.root.title(f"{path.name} — {APP_NAME}")
        self.notes_box.delete("1.0", "end")
        self.notes_box.insert("1.0", get_note_for_file(path))
        self.status_var.set(f"Opened {path.name} ({self.total_pages} page/section(s))")

    def _render_current(self) -> None:
        if self.total_pages <= 0:
            self.page_var.set("0 / 0")
            return
        self.page_var.set(f"{self.page_index + 1} / {self.total_pages}")

        if self.doc_mode == "pdf" and self.pdf_doc is not None:
            page = self.pdf_doc[self.page_index]
            pil_img = page.render(scale=self.zoom).to_pil()
            if self.night_mode:
                from PIL import ImageOps
                pil_img = ImageOps.invert(pil_img.convert("RGB"))
            self.photo_ref = ImageTk.PhotoImage(pil_img)
            self.canvas.delete("all")
            self.canvas.create_image(12, 12, anchor="nw", image=self.photo_ref)
            self.canvas.configure(scrollregion=(0, 0, pil_img.width + 24, pil_img.height + 24))
            self.canvas.yview_moveto(0)
        elif self.doc_mode == "text" and self.chapters:
            title, body = self.chapters[self.page_index]
            self._set_text_content(f"{title}\n{'=' * len(title)}\n\n{body}")

    def _step_page(self, delta: int) -> None:
        if self.total_pages <= 0:
            return
        new_idx = max(0, min(self.total_pages - 1, self.page_index + delta))
        if new_idx != self.page_index:
            self.page_index = new_idx
            self._render_current()

    def _adjust_zoom(self, delta: float) -> None:
        self.zoom = max(0.6, min(3.0, round(self.zoom + delta, 2)))
        if self.doc_mode == "pdf":
            self._render_current()
        else:
            size = max(9, min(22, int(12 * self.zoom / 1.35)))
            self.text_view.configure(font=("Georgia", size))

    def _toggle_night(self) -> None:
        self.night_mode = not self.night_mode
        if self.night_mode:
            self.canvas.configure(bg="#1f2937")
            self.text_view.configure(bg="#18181b", fg="#e4e4e7")
        else:
            self.canvas.configure(bg="#e5e7eb")
            self.text_view.configure(bg="#ffffff", fg="#111827")
        self._render_current()

    def _toggle_notes(self) -> None:
        if self.notes_visible:
            self.paned.forget(self.notes_frame)
            self.notes_visible = False
        else:
            self.paned.add(self.notes_frame, weight=1)
            self.notes_visible = True

    def _on_note_edit(self, _event) -> None:
        if self.current_file:
            save_note_for_file(self.current_file, self.notes_box.get("1.0", "end").strip())

    def _export_text(self) -> None:
        if not self.current_file:
            return
        out = filedialog.asksaveasfilename(defaultextension=".txt", initialfile=f"{self.current_file.stem}.txt")
        if not out:
            return
        if self.doc_mode == "pdf" and self.pdf_reader:
            txt = "\n\n".join(p.extract_text() or "" for p in self.pdf_reader.pages)
        else:
            txt = "\n\n".join(body for _, body in self.chapters)
        Path(out).write_text(txt, encoding="utf-8")
        self.status_var.set(f"Exported text to {out}")


def main() -> None:
    root = tk.Tk()
    ReadPureApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
