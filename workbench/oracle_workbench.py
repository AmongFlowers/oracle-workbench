from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk
from tempfile import TemporaryDirectory
from zipfile import ZipFile

import cv2
import numpy as np
from PIL import Image, ImageOps, ImageTk

from extract_oracle import IMAGE_EXTS, brush_mask, process
from oracle_font import GLYPH_SCALE, build_font, export_image as export_glyph_image, merge_fonts
from oracle_vector import ensure_vector
from oracle_version import APP_VERSION


def data_root():
    if not getattr(sys, "frozen", False):
        return Path(__file__).resolve().parents[1]
    if sys.platform == "win32":
        return Path(sys.executable).resolve().parent
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "OracleWorkbench"
    return Path.home() / "OracleWorkbench"


ROOT = data_root()
SOURCE = ROOT / "source"
ORACLE = ROOT / "oracle"
ENCODING = ROOT / "encoding"
IMAGE_EXPORT = ROOT / "images"
ARCHIVE_EXTS = (".zip", ".rar", ".7z", ".tar", ".tar.gz", ".tgz", ".tar.bz2", ".tbz2", ".tar.xz", ".txz")
STATE = ROOT / "workbench" / "review.json"


def configure_style(window):
    style = ttk.Style(window)
    style.theme_use("clam")
    paper, surface, ink, accent = "#f4f1eb", "#fffdf8", "#242c28", "#28594c"
    window.configure(background=paper)
    style.configure(".", background=paper, foreground=ink)
    style.configure("Title.TLabel", font=("TkDefaultFont", 20, "bold"), foreground=ink)
    style.configure("Status.TLabel", background="#e8eee8", foreground="#28463b", padding=(10, 6))
    style.configure("TLabelframe", bordercolor="#d8d8cf", relief="solid")
    style.configure("TLabelframe.Label", foreground=accent, font=("TkDefaultFont", 10, "bold"))
    style.configure("TButton", padding=(8, 4), background=surface, bordercolor="#d1d7cd")
    style.map("TButton", background=[("active", "#e5eee8")])
    style.configure("Primary.TButton", background=accent, foreground="white", bordercolor=accent)
    style.map("Primary.TButton", background=[("disabled", "#dce3dd"), ("pressed", "#194438"), ("active", "#346e5f")],
              foreground=[("disabled", "#5d6b63")])
    style.configure("Treeview", rowheight=33, background=surface, fieldbackground=surface, foreground=ink)
    style.configure("Treeview.Heading", padding=(6, 7), background="#e8eee8", foreground=ink)
    style.map("Treeview", background=[("selected", "#cfe4d8")], foreground=[("selected", "#193c30")])


def center_window(window, parent=None):
    window.update_idletasks()
    width = window.winfo_width() or window.winfo_reqwidth()
    height = window.winfo_height() or window.winfo_reqheight()
    if parent is not None and parent.winfo_ismapped():
        x = parent.winfo_rootx() + (parent.winfo_width() - width) // 2
        y = parent.winfo_rooty() + (parent.winfo_height() - height) // 2
    else:
        x = (window.winfo_screenwidth() - width) // 2
        y = (window.winfo_screenheight() - height) // 2
    window.geometry(f"{width}x{height}+{max(0, x)}+{max(0, y)}")


class FlowFrame(ttk.Frame):
    """Lay out toolbar groups left-to-right and wrap them as the window narrows."""

    def __init__(self, parent):
        super().__init__(parent)
        self.items = []
        self.layout_pending = False
        self.current_height = 0
        self.pack_propagate(False)
        self.bind("<Configure>", self.layout)

    def add(self, widget):
        self.items.append(widget)
        widget.place(x=0, y=0)
        self.after_idle(self.layout)

    def layout(self, _event=None):
        if self.layout_pending:
            return
        self.layout_pending = True

        def arrange():
            self.layout_pending = False
            available = max(1, self.winfo_width())
            x = y = row_height = 0
            gap = 8
            for widget in self.items:
                width = widget.winfo_reqwidth()
                height = widget.winfo_reqheight()
                if x and x + width > available:
                    x = 0
                    y += row_height + gap
                    row_height = 0
                widget.place(x=x, y=y)
                x += width + gap
                row_height = max(row_height, height)
            height = max(1, y + row_height)
            if height != self.current_height:
                self.current_height = height
                self.configure(height=height)

        self.after_idle(arrange)


def round_stroke_edges(image, strength):
    ink = (np.asarray(image) < 128).astype(np.uint8) * 255
    padded = cv2.copyMakeBorder(ink, 1, 1, 1, 1, cv2.BORDER_CONSTANT, value=0)
    distance = cv2.distanceTransform(padded, cv2.DIST_L2, 5)[1:-1, 1:-1]
    interior = distance[ink != 0]
    if not interior.size:
        return image.copy()
    # Size the rounding to the stroke rather than the scan resolution.
    radius = max(1, min(24, round(float(np.percentile(interior, 70)) * strength)))
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * radius + 1, 2 * radius + 1))
    rounded = cv2.morphologyEx(ink, cv2.MORPH_OPEN, kernel, borderType=cv2.BORDER_REPLICATE)
    rounded = cv2.GaussianBlur(rounded, (0, 0), max(0.6, radius / 2), borderType=cv2.BORDER_REPLICATE)
    return Image.fromarray(np.where(rounded >= 128, 0, 255).astype(np.uint8))


class Workbench:
    def __init__(self, window):
        self.window = window
        configure_style(window)
        window.title(f"甲骨文字体工作台 {APP_VERSION}")
        window.geometry("1210x700")
        window.minsize(760, 650)
        self.records = json.loads(STATE.read_text(encoding="utf-8")) if STATE.exists() else {}
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.busy = False
        self.series = tk.StringVar()
        self.status = tk.StringVar()
        self.export_status = tk.StringVar()
        self.library_status = tk.StringVar()
        self.library = None
        self.character = tk.StringVar()
        self.threshold = tk.IntVar(value=115)
        self.glyph_scale = tk.DoubleVar(value=GLYPH_SCALE)
        self.image_format = tk.StringVar(value="PNG")
        self.image_pixels = tk.IntVar(value=1000)
        self.current = None
        self.strokes = []
        self.active_stroke = self.image_bounds = None
        self.brush_width = tk.IntVar(value=32)
        self.erase = tk.BooleanVar()
        self.photos = {}
        self.controls = []

        body = ttk.Frame(window, padding=16)
        body.pack(expand=True, fill="both")
        ttk.Label(body, text="甲骨文字体工作台", style="Title.TLabel").pack(anchor="w", pady=(0, 9))
        ttk.Label(body, text="提取与修图 → 确认并生成 SVG 轮廓 → 导出图片或 TTF。两种输出共用同一份矢量轮廓。").pack(anchor="w", pady=(0, 9))
        toolbar = FlowFrame(body)
        toolbar.pack(fill="x")
        series_tools = ttk.LabelFrame(toolbar, text="系列与提取", padding=5)
        toolbar.add(series_tools)
        manage_tools = ttk.LabelFrame(toolbar, text="系列图片管理", padding=5)
        toolbar.add(manage_tools)
        output_tools = ttk.LabelFrame(toolbar, text="图片导出与总集", padding=5)
        toolbar.add(output_tools)
        toolbar = series_tools
        ttk.Label(toolbar, text="系列").pack(side="left")
        self.series_box = ttk.Combobox(toolbar, textvariable=self.series, state="readonly", width=16)
        self.series_box.pack(side="left", padx=(6, 8))
        self.series_box.bind("<<ComboboxSelected>>", lambda _: self.populate())
        self.button(toolbar, "导入系列", self.import_series, primary=True)
        self.button(toolbar, "重新扫描", self.scan)
        self.button(toolbar, "批量提取未处理照片", self.batch)
        toolbar = manage_tools
        self.button(toolbar, "添加字形图片", self.add_glyph_image)
        self.button(toolbar, "替换所选图片", self.replace_glyph_image)
        self.button(toolbar, "删除所选图片", self.delete_glyph_image)
        toolbar = output_tools
        self.button(toolbar, "导出本系列图片", self.export_images)
        ttk.Label(toolbar, text="字体放大").pack(side="left", padx=(8, 2))
        scale = ttk.Spinbox(toolbar, from_=1.00, to=1.35, increment=0.05, width=5, textvariable=self.glyph_scale)
        scale.pack(side="left")
        ttk.Label(toolbar, text="倍").pack(side="left", padx=(2, 8))
        self.controls.append(scale)
        self.button(toolbar, "总工作台", self.open_library)

        panels = ttk.Frame(body)
        panels.pack(expand=True, fill="both", pady=12)
        panels.columnconfigure(1, weight=3, uniform="preview")
        panels.columnconfigure(2, weight=2, uniform="preview")
        panels.rowconfigure(0, weight=1)
        files = ttk.Frame(panels)
        files.grid(row=0, column=0, sticky="ns", padx=(0, 10))
        self.listbox = tk.Listbox(files, width=24, exportselection=False, background="#fffdf8",
                                  foreground="#242c28", selectbackground="#cfe4d8",
                                  selectforeground="#193c30", relief="flat", highlightthickness=0)
        scroll = ttk.Scrollbar(files, command=self.listbox.yview)
        self.listbox.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.listbox.pack(side="left", fill="y")
        self.listbox.bind("<<ListboxSelect>>", self.select)
        self.listbox.bind("<Button-2>", self.show_file_menu)
        self.listbox.bind("<Button-3>", self.show_file_menu)
        self.listbox.bind("<Control-Button-1>", self.show_file_menu)
        self.window.bind_all("<Return>", self.confirm_and_next)
        self.original = self.preview(panels, 1, "原图 · 涂抹要提取的甲骨文笔画")
        self.result = self.preview(panels, 2, "PNG 编辑稿 · 确认后生成矢量轮廓")
        self.original.bind("<ButtonPress-1>", self.start_stroke)
        self.original.bind("<B1-Motion>", self.move_stroke)
        self.original.bind("<ButtonRelease-1>", self.end_stroke)

        brushes = ttk.LabelFrame(body, text="原图选区", padding=5)
        brushes.pack(fill="x", pady=(0, 8))
        ttk.Label(brushes, text="笔刷宽度").pack(side="left")
        width = ttk.Spinbox(brushes, from_=4, to=160, increment=4, width=5, textvariable=self.brush_width)
        width.pack(side="left", padx=5)
        self.controls.append(width)
        erase = ttk.Checkbutton(brushes, text="橡皮擦", variable=self.erase)
        erase.pack(side="left", padx=(0, 8))
        self.controls.append(erase)
        self.button(brushes, "撤销一笔", self.undo_stroke)
        self.button(brushes, "清空涂抹", self.clear_strokes)

        review = ttk.Frame(body)
        review.pack(fill="x")
        extraction = ttk.LabelFrame(review, text="提取与修图", padding=5)
        extraction.pack(side="left", padx=(0, 8))
        confirmation = ttk.LabelFrame(review, text="复核与保存", padding=5)
        confirmation.pack(side="left")
        review = extraction
        ttk.Label(review, text="黑度阈值").pack(side="left")
        spin = ttk.Spinbox(review, from_=30, to=210, width=5, textvariable=self.threshold)
        spin.pack(side="left", padx=5)
        self.controls.append(spin)
        self.button(review, "从涂抹区重新提取", self.extract_one)
        self.button(review, "恢复灰度 115", self.reset_threshold)
        self.button(review, "修图（涂黑／擦白）", self.edit_result)
        review = confirmation
        ttk.Label(review, text="输入字").pack(side="left", padx=(16, 0))
        entry = ttk.Entry(review, textvariable=self.character, width=6)
        entry.pack(side="left", padx=5)
        self.controls.append(entry)
        self.button(review, "确认字形", self.approve, primary=True)
        self.button(review, "取消确认", self.unapprove)
        self.button(review, "保存进度", self.save_draft)
        ttk.Label(body, textvariable=self.status, wraplength=950, style="Status.TLabel").pack(fill="x", pady=(10, 0))
        self.scan()

    @staticmethod
    def archive_tool():
        candidates = []
        if getattr(sys, "frozen", False):
            candidates.append(Path(sys._MEIPASS) / "tools" / ("7z.exe" if sys.platform == "win32" else "7zz"))
        else:
            tools = Path(__file__).resolve().parents[1] / "package" / "tools"
            candidates.extend((tools / "mac" / "7zz", tools / "7z.exe"))
        candidates.extend(Path(name) for name in ("7z", "7zz", "7za"))
        for candidate in candidates:
            resolved = candidate if candidate.is_file() else shutil.which(str(candidate))
            if resolved:
                return Path(resolved).resolve()
        return None

    @staticmethod
    def unpack_with_tool(archive, destination):
        tool = Workbench.archive_tool()
        if not tool:
            raise ValueError("安装包缺少 RAR/7Z 解压组件，请安装最新完整版本。")
        result = subprocess.run([str(tool), "x", "-y", "-p", "-sccUTF-8", f"-o{destination}", str(archive)],
                                capture_output=True, stdin=subprocess.DEVNULL, text=True,
                                encoding="utf-8", errors="replace",
                                creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0)
        if result.returncode:
            details = (result.stdout + "\n" + result.stderr).strip()
            raise ValueError(f"压缩包解压失败（{result.returncode}）：\n{details[-1800:]}")

    @staticmethod
    def archive_suffix(path):
        lower = path.name.lower()
        return next((suffix for suffix in ARCHIVE_EXTS if lower.endswith(suffix)), path.suffix.lower())

    @staticmethod
    def safe_extract_path(root, name):
        parts = Path(name.replace(chr(92), "/")).parts
        if not parts or any(not part or part.startswith(".") or part in ("..", "__MACOSX")
                           or any(char in part for char in ':*?"<>|') for part in parts):
            return None
        target = (root / Path(*parts)).resolve()
        return target if target.is_relative_to(root.resolve()) else None

    def import_series(self):
        patterns = " ".join(f"*{suffix}" for suffix in ARCHIVE_EXTS)
        filename = filedialog.askopenfilename(parent=self.window, title="导入系列压缩包",
                                              filetypes=[("压缩包", patterns), ("所有文件", "*")])
        if not filename:
            return
        archive = Path(filename)

        def work():
            imported, skipped = 0, 0
            series = set()
            root = SOURCE.resolve()
            with TemporaryDirectory() as extracted:
                extracted = Path(extracted)
                suffix = self.archive_suffix(archive)
                if suffix == ".zip":
                    with ZipFile(archive) as bundle:
                        for member in bundle.infolist():
                            target = self.safe_extract_path(extracted, member.filename)
                            if target and not member.is_dir():
                                target.parent.mkdir(parents=True, exist_ok=True)
                                with bundle.open(member) as source, target.open("wb") as output:
                                    shutil.copyfileobj(source, output)
                elif suffix in (".tar", ".tar.gz", ".tgz", ".tar.bz2", ".tbz2", ".tar.xz", ".txz"):
                    with tarfile.open(archive) as bundle:
                        for member in bundle.getmembers():
                            target = self.safe_extract_path(extracted, member.name)
                            if target and member.isfile():
                                target.parent.mkdir(parents=True, exist_ok=True)
                                with bundle.extractfile(member) as source, target.open("wb") as output:
                                    shutil.copyfileobj(source, output)
                else:
                    self.unpack_with_tool(archive, extracted)
                image_files = sorted(path for path in extracted.rglob("*")
                                     if path.is_file() and not path.is_symlink()
                                     and path.resolve().is_relative_to(extracted.resolve())
                                     and path.suffix.lower() in IMAGE_EXTS
                                     and not any(part.startswith(".") for part in path.relative_to(extracted).parts))
                for source in image_files:
                    relative = source.relative_to(extracted)
                    parts = list(relative.parts)
                    if len(parts) == 1:
                        parts.insert(0, archive.stem.strip(". ") or "导入系列")
                    target = root.joinpath(*parts)
                    if target.exists():
                        skipped += 1
                        continue
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(source, target)
                    series.add(parts[0])
                    imported += 1
            return imported, skipped, sorted(series)

        def done(result):
            imported, skipped, series = result
            if series:
                self.series.set(series[0])
            self.scan()
            self.status.set(f"导入完成：{len(series)} 个系列，新增 {imported} 张，跳过 {skipped} 张同名图片。"
                            if series else "压缩包中没有可导入的图片。")

        self.run("正在导入系列压缩包…", work, done)

    def button(self, parent, label, command, *, primary=False):
        button = ttk.Button(parent, text=label, command=command,
                            style="Primary.TButton" if primary else "TButton")
        button.pack(side="left", padx=(0, 5))
        self.controls.append(button)

    def selected_source_path(self):
        selection = self.listbox.curselection()
        if not selection or not self.files:
            self.status.set("请先在左侧列表中选择一个字形。")
            return None
        return self.files[selection[0]]

    def show_file_menu(self, event):
        index = self.listbox.nearest(event.y)
        if index < 0 or index >= len(self.files):
            return "break"
        self.listbox.selection_clear(0, tk.END)
        self.listbox.selection_set(index)
        self.listbox.activate(index)
        self.listbox.event_generate("<<ListboxSelect>>")
        menu = tk.Menu(self.window, tearoff=False)
        menu.add_command(label="重命名输入字", command=self.rename_input_character)
        menu.tk_popup(event.x_root, event.y_root)
        menu.grab_release()
        return "break"

    def rename_input_character(self):
        path = self.selected_source_path()
        if not path:
            return
        old = self.record(path).get("character", "")
        character = simpledialog.askstring("重命名输入字", "请输入一个现代汉字作为输入字：",
                                           initialvalue=old, parent=self.window)
        if character is None:
            return
        character = character.strip()
        if len(character) != 1 or not character.isprintable() or character.isspace():
            messagebox.showerror("输入字无效", "请输入一个汉字或其他单字符。", parent=self.window)
            return
        record = self.record(path)
        self.records[self.key(path)] = {**record, "source": path.stat().st_mtime_ns, "character": character}
        self.save()
        self.populate(path)
        self.status.set(f"已将「{path.stem}」的输入字改为「{character}」。重新导出 TTF 后生效。")

    def invalidate_glyph(self, path):
        key = self.key(path)
        for candidate in (self.png(path), ORACLE / Path(key).with_suffix(".png")):
            candidate.with_suffix(".svg").unlink(missing_ok=True)
            candidate.unlink(missing_ok=True)
        self.records.pop(key, None)
        series = path.relative_to(SOURCE).parts[0]
        for extension in ("svg", "png", "jpg"):
            directory = IMAGE_EXPORT / series / extension
            manifest = directory / f".export-{extension}.json"
            if not manifest.is_file():
                continue
            try:
                data = json.loads(manifest.read_text(encoding="utf-8"))
                rows = data.get("图片", [])
            except (OSError, ValueError, AttributeError):
                continue
            remaining = []
            for row in rows:
                if row.get("原图") == key:
                    (directory / row.get("文件", "")).unlink(missing_ok=True)
                else:
                    remaining.append(row)
            if remaining:
                data["图片"] = remaining
                manifest.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            else:
                manifest.unlink(missing_ok=True)
        self.save()

    def add_glyph_image(self):
        series = self.series.get().strip()
        if not series:
            self.status.set("请先选择一个系列。")
            return
        filename = filedialog.askopenfilename(parent=self.window, title="添加字形图片",
                                              filetypes=[("图片", " ".join(f"*{ext}" for ext in sorted(IMAGE_EXTS)))])
        if not filename:
            return
        suggested = re.sub(r"[0-9]+$", "", Path(filename).stem)
        character = simpledialog.askstring("填写新字", "请输入这张图片对应的输入字：",
                                           initialvalue=suggested if len(suggested) == 1 else "",
                                           parent=self.window)
        if character is None:
            return
        character = character.strip()
        if len(character) != 1 or not character.isprintable() or character.isspace():
            messagebox.showerror("输入字无效", "请输入一个汉字或其他单字符。", parent=self.window)
            return
        target = SOURCE / series / Path(filename).name
        if target.exists() and not messagebox.askokcancel("替换同名图片", f"「{target.name}」已经存在，是否替换？",
                                                          parent=self.window):
            return
        if target.exists():
            self.invalidate_glyph(target)
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(filename, target)
        except OSError as exc:
            messagebox.showerror("添加失败", str(exc), parent=self.window)
            return
        self.records[self.key(target)] = {"source": target.stat().st_mtime_ns, "character": character}
        self.save()
        self.scan()
        self.populate(target)
        self.status.set(f"已添加「{character}」对应的图片。请提取并确认后再导出。")

    def replace_glyph_image(self):
        target = self.selected_source_path()
        if not target:
            return
        filename = filedialog.askopenfilename(parent=self.window, title=f"替换「{target.name}」",
                                              filetypes=[("图片", " ".join(f"*{ext}" for ext in sorted(IMAGE_EXTS)))])
        if not filename:
            return
        if not messagebox.askokcancel("替换字形图片", f"将替换「{target.name}」，原来的提取和修图记录会清除。是否继续？",
                                      parent=self.window):
            return
        character = self.record(target).get("character", "")
        self.invalidate_glyph(target)
        try:
            shutil.copy2(filename, target)
        except OSError as exc:
            messagebox.showerror("替换失败", str(exc), parent=self.window)
            return
        if character:
            self.records[self.key(target)] = {"source": target.stat().st_mtime_ns, "character": character}
            self.save()
        self.scan()
        self.populate(target)
        self.status.set(f"已替换「{character or target.name}」的图片。请重新提取、修图和确认。")

    def delete_glyph_image(self):
        target = self.selected_source_path()
        if not target:
            return
        if not messagebox.askokcancel("删除字形图片", f"将删除「{target.name}」以及它的内部处理图和图片导出记录。是否继续？",
                                      parent=self.window):
            return
        self.invalidate_glyph(target)
        try:
            target.unlink()
        except OSError as exc:
            messagebox.showerror("删除失败", str(exc), parent=self.window)
            return
        self.scan()
        self.status.set(f"已删除「{target.name}」。对应旧 TTF 会在总工作台显示有更新。")

    def preview(self, parent, column, title):
        frame = ttk.LabelFrame(parent, text=title, padding=4)
        frame.grid(row=0, column=column, sticky="nsew", padx=4)
        canvas = tk.Canvas(frame, width=10, height=10, bg="#f3f1eb", highlightthickness=0)
        canvas.pack(expand=True, fill="both")
        canvas.bind("<Configure>", lambda event: self.draw(event.widget))
        return canvas

    def scan(self):
        self.groups = {}
        for path in sorted(SOURCE.rglob("*")):
            relative = path.relative_to(SOURCE)
            if path.is_file() and len(relative.parts) > 1 and path.suffix.lower() in IMAGE_EXTS and not any(
                part.startswith(".") for part in relative.parts
            ):
                self.groups.setdefault(relative.parts[0], []).append(path)
        self.series_box["values"] = list(self.groups)
        if self.series.get() not in self.groups:
            self.series.set(next(iter(self.groups), ""))
        self.populate()

    def key(self, path):
        return path.relative_to(SOURCE).as_posix()

    def png(self, path):
        return ORACLE / (self.key(path) + ".png")

    def available(self, path):
        old = ORACLE / Path(self.key(path)).with_suffix(".png")
        for candidate in (self.png(path), old):
            if candidate.is_file() and candidate.stat().st_mtime_ns >= path.stat().st_mtime_ns:
                return candidate
        return None

    def record(self, path):
        record = self.records.get(self.key(path), {})
        return record if record.get("source") == path.stat().st_mtime_ns else {}

    def approved(self, path):
        png = self.available(path)
        record = self.record(path)
        return bool(png and record.get("approved") == png.stat().st_mtime_ns)

    def populate(self, selected=None):
        scroll_position = self.listbox.yview()
        self.files = self.groups.get(self.series.get(), [])
        self.listbox.delete(0, tk.END)
        count = 0
        for path in self.files:
            approved = self.approved(path)
            count += approved
            marker = "✓" if approved else "○" if self.available(path) else "·"
            character = self.record(path).get("character", "")
            label = character or path.stem
            self.listbox.insert(tk.END, f"{marker}  {label}")
        self.status.set(f"共 {len(self.files)} 张，已确认 {count} 张。" if self.files else "点击「导入系列」选择包含图片的 ZIP。")
        if self.files:
            index = self.files.index(selected) if selected in self.files else 0
            self.listbox.selection_set(index)
            if scroll_position:
                self.listbox.yview_moveto(scroll_position[0])
            else:
                self.listbox.see(index)
        self.select()
        self.refresh_export_status()

    def next_file(self, _event=None):
        if self.busy or not self.files:
            return "break"
        selection = self.listbox.curselection()
        current_index = selection[0] if selection else -1
        next_index = min(current_index + 1, len(self.files) - 1)
        self.listbox.selection_clear(0, tk.END)
        self.listbox.selection_set(next_index)
        self.listbox.activate(next_index)
        self.listbox.see(next_index)
        self.listbox.event_generate("<<ListboxSelect>>")
        return "break"

    def confirm_and_next(self, _event=None):
        if _event:
            try:
                event_top = self.window.tk.call("winfo", "toplevel", str(_event.widget))
            except tk.TclError:
                event_top = str(self.window)
        else:
            event_top = str(self.window)
        if self.busy or event_top != str(self.window):
            return "break"
        if self.approve():
            self.next_file()
        return "break"

    def select(self, _event=None):
        selection = self.listbox.curselection()
        self.current = self.files[selection[0]] if selection else None
        self.photos.clear()
        self.strokes = []
        self.active_stroke = None
        if self.current:
            record = self.record(self.current)
            settings = record.get("draft", record)
            suggested = re.sub(r"[0-9]+$", "", self.current.stem)
            self.character.set(settings.get("character", suggested if len(suggested) == 1 else ""))
            self.threshold.set(settings.get("threshold", 115))
            self.strokes = deepcopy(settings.get("strokes", []))
            try:
                with Image.open(self.current) as photo:
                    photo.draft("RGB", (1200, 1000))
                    self.photos[self.original] = self.thumbnail(ImageOps.exif_transpose(photo).convert("RGB"))
                png = self.available(self.current)
                if png:
                    with Image.open(png) as photo:
                        self.photos[self.result] = self.thumbnail(photo.copy())
            except (OSError, ValueError) as exc:
                self.status.set(str(exc))
        else:
            self.character.set("")
        self.draw(self.original)
        self.draw(self.result)

    @staticmethod
    def thumbnail(photo):
        photo.thumbnail((1200, 1000), Image.Resampling.LANCZOS)
        return photo

    def draw(self, canvas):
        canvas.delete("all")
        photo = self.photos.get(canvas)
        if canvas is self.original:
            self.image_bounds = None
        if photo is None:
            if canvas is self.result and self.current:
                canvas.create_text(canvas.winfo_width() / 2, canvas.winfo_height() / 2, text="等待提取", fill="#555")
            return
        w, h = canvas.winfo_width(), canvas.winfo_height()
        scale = min(w / photo.width, h / photo.height)
        pw, ph = max(1, round(photo.width * scale)), max(1, round(photo.height * scale))
        rendered = photo.resize((pw, ph), Image.Resampling.LANCZOS)
        if canvas is self.original and self.strokes:
            selection = Image.fromarray(brush_mask(pw, ph, self.strokes)).point([0] * 255 + [102])
            rendered.paste("#008de0", (0, 0, pw, ph), selection)
        canvas.rendered = ImageTk.PhotoImage(rendered)
        x, y = (w - pw) / 2, (h - ph) / 2
        canvas.create_image(x, y, anchor="nw", image=canvas.rendered)
        if canvas is self.original:
            self.image_bounds = x, y, pw, ph

    def normalized(self, event):
        x, y, w, h = self.image_bounds
        return min(1, max(0, (event.x - x) / w)), min(1, max(0, (event.y - y) / h))

    def start_stroke(self, event):
        if not self.image_bounds or self.busy:
            return
        x, y, w, h = self.image_bounds
        if not (x <= event.x < x + w and y <= event.y < y + h):
            return
        try:
            width = self.brush_width.get()
            if not 4 <= width <= 160:
                raise ValueError()
        except (tk.TclError, ValueError):
            self.status.set("笔刷宽度请输入 4 到 160。")
            return
        self.active_stroke = {
            "radius": width / (2 * min(w, h)), "erase": self.erase.get(),
            "points": [list(self.normalized(event))],
        }
        self.strokes.append(self.active_stroke)
        self.draw(self.original)

    def move_stroke(self, event):
        if self.active_stroke and self.image_bounds and not self.busy:
            point = list(self.normalized(event))
            if point != self.active_stroke["points"][-1]:
                self.active_stroke["points"].append(point)
                self.draw(self.original)

    def end_stroke(self, event):
        self.move_stroke(event)
        self.active_stroke = None

    def undo_stroke(self):
        if self.strokes:
            self.strokes.pop()
            self.draw(self.original)

    def clear_strokes(self):
        self.strokes.clear()
        self.draw(self.original)

    def save(self):
        STATE.parent.mkdir(parents=True, exist_ok=True)
        temporary = STATE.with_suffix(".tmp")
        temporary.write_text(json.dumps(self.records, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(STATE)

    def save_draft(self):
        path = self.current
        if not path:
            self.status.set("请先选中一张照片。")
            return
        threshold = self.read_threshold()
        if threshold is None:
            return
        record = self.record(path)
        self.records[self.key(path)] = {
            **record, "source": path.stat().st_mtime_ns,
            "draft": {"strokes": deepcopy(self.strokes), "threshold": threshold,
                      "character": self.character.get().strip()},
        }
        self.save()
        self.status.set(f"已保存「{path.stem}」的编辑进度。导出使用已确认的字形。")

    def read_threshold(self):
        try:
            threshold = self.threshold.get()
            if 30 <= threshold <= 210:
                return threshold
        except tk.TclError:
            pass
        self.status.set("请输入 30 到 210 之间的黑度阈值。")
        return None

    def reset_threshold(self):
        self.threshold.set(115)
        self.status.set("灰度阈值已恢复为 115。重新提取后生效。")

    def read_glyph_scale(self):
        try:
            scale = self.glyph_scale.get()
            if 1.0 <= scale <= 1.35:
                return scale
        except tk.TclError:
            pass
        self.status.set("字体放大比例请输入 1.00 到 1.35。")
        return None

    def read_image_settings(self):
        image_format = self.image_format.get().strip().upper()
        if image_format not in {"SVG", "PNG", "JPG"}:
            self.status.set("图片格式请选择 SVG、PNG 或 JPG。")
            return None
        try:
            pixels = self.image_pixels.get()
            if 128 <= pixels <= 4096:
                return image_format.lower(), pixels
        except tk.TclError:
            pass
        self.status.set("图片像素请输入 128 到 4096。")
        return None

    def run(self, message, operation, finish, *, parent=None):
        self.busy = True
        self.status.set(message)
        for control in [*self.controls, self.series_box, self.listbox]:
            control.configure(state="disabled")
        future = self.pool.submit(operation)

        def poll():
            if not future.done():
                self.window.after(150, poll)
                return
            self.busy = False
            for control in [*self.controls, self.listbox]:
                control.configure(state="normal")
            self.series_box.configure(state="readonly")
            try:
                finish(future.result())
            except Exception as exc:
                self.status.set(str(exc))
                if parent is self.library and parent is not None:
                    self.library_status.set(str(exc))
                messagebox.showerror("操作失败", str(exc), parent=parent or self.window)

        self.window.after(150, poll)

    def write_png(self, path, strokes=None, threshold=115):
        destination = self.png(path)
        temporary = destination.with_suffix(".tmp.png")
        try:
            process(path, temporary, strokes=strokes, threshold=threshold)
            temporary.replace(destination)
        finally:
            temporary.unlink(missing_ok=True)

    def batch(self):
        pending = [path for path in self.files if not self.available(path)]
        if not pending:
            self.status.set("当前系列没有待提取的照片。")
            return

        def work():
            failures = []
            for path in pending:
                try:
                    self.write_png(path)
                except Exception as exc:
                    failures.append(f"{path.name}：{exc}")
            return failures

        def done(failures):
            self.populate(self.current)
            self.status.set(f"已提取 {len(pending) - len(failures)} 张。请对照原图逐字确认。")
            if failures:
                messagebox.showwarning("部分照片提取失败", "\n".join(failures[:10]), parent=self.window)

        self.run(f"正在提取 {len(pending)} 张照片…", work, done)

    def extract_one(self):
        path = self.current
        if not path:
            return
        if not self.strokes:
            self.status.set("请先在左侧原图涂抹要提取的笔画。")
            return
        threshold = self.read_threshold()
        if threshold is None:
            return
        strokes, character = deepcopy(self.strokes), self.character.get().strip()
        source = path.stat().st_mtime_ns

        def done(_):
            self.records[self.key(path)] = dict(source=source, strokes=strokes, threshold=threshold, character=character)
            self.save()
            self.populate(path)

        self.run(f"正在从涂抹区提取 {path.name}…", lambda: self.write_png(path, strokes, threshold), done)

    def edit_result(self):
        path = self.current
        png = self.available(path) if path else None
        if not png:
            self.status.set("请先提取此字，再修图。")
            return
        with Image.open(png) as image:
            original = image.convert("L")
        dialog = tk.Toplevel(self.window)
        dialog.configure(background="#f4f1eb")
        dialog.title(f"修图 · {self.series.get()} · {path.stem}")
        dialog.transient(self.window)
        dialog.grab_set()
        actions = ttk.LabelFrame(dialog, text="画笔与清理", padding=6)
        actions.pack(fill="x", padx=8, pady=(8, 4))
        mode = tk.IntVar(dialog, value=255)
        width = tk.IntVar(dialog, value=12)
        rounding = tk.StringVar(dialog, value="标准")
        for label, value in (("擦白去毛刺", 255), ("涂黑补笔画", 0)):
            ttk.Radiobutton(actions, text=label, variable=mode, value=value).pack(side="left")
        ttk.Label(actions, text="笔刷宽度").pack(side="left", padx=6)
        ttk.Spinbox(actions, from_=1, to=100, width=5, textvariable=width).pack(side="left")
        preview = original.copy()
        preview.thumbnail((680, 570))
        base_w, base_h = preview.size
        w, h = base_w, base_h
        zoom_percent = 100
        viewport = ttk.Frame(dialog, padding=(8, 0, 8, 8))
        viewport.pack(fill="both", expand=True)
        viewport.columnconfigure(0, weight=1)
        viewport.rowconfigure(0, weight=1)
        canvas = tk.Canvas(viewport, width=680, height=570, highlightthickness=0)
        canvas.grid(row=0, column=0, sticky="nsew")
        horizontal = ttk.Scrollbar(viewport, orient="horizontal", command=canvas.xview)
        vertical = ttk.Scrollbar(viewport, orient="vertical", command=canvas.yview)
        horizontal.grid(row=1, column=0, sticky="ew")
        vertical.grid(row=0, column=1, sticky="ns")
        canvas.configure(xscrollcommand=horizontal.set, yscrollcommand=vertical.set)
        item = canvas.create_image(0, 0, anchor="nw")
        strokes = []

        def paint(image, marks):
            result = image.copy()
            for mark in marks:
                if isinstance(mark, float):
                    result = round_stroke_edges(result, mark)
                else:
                    color, stroke = mark
                    mask = Image.fromarray(brush_mask(*image.size, [stroke]))
                    result.paste(color, mask=mask)
            return result

        edited_preview = original

        def redraw(refresh=True):
            nonlocal edited_preview
            if refresh:
                edited_preview = paint(original, strokes)
            rendered = edited_preview.resize((w, h), Image.Resampling.BILINEAR)
            canvas.rendered = ImageTk.PhotoImage(rendered)
            canvas.itemconfigure(item, image=canvas.rendered)
            canvas.configure(scrollregion=(0, 0, w, h))

        zoom_label = tk.StringVar(dialog, value="100%")

        def set_zoom(percent):
            nonlocal w, h, zoom_percent
            zoom_percent = min(800, max(25, percent))
            w = max(1, round(base_w * zoom_percent / 100))
            h = max(1, round(base_h * zoom_percent / 100))
            zoom_label.set(f"{zoom_percent:.0f}%")
            redraw(refresh=False)

        pending_zoom = None
        wheel_job = None
        aqua = canvas.tk.call("tk", "windowingsystem") == "aqua"

        def apply_wheel_zoom():
            nonlocal wheel_job
            wheel_job = None
            target, cursor_x, cursor_y = pending_zoom
            x = canvas.canvasx(cursor_x) / w
            y = canvas.canvasy(cursor_y) / h
            set_zoom(target)
            canvas.xview_moveto((x * w - cursor_x) / w)
            canvas.yview_moveto((y * h - cursor_y) / h)

        def wheel_zoom(event):
            nonlocal pending_zoom, wheel_job
            if event.num in (4, 5):
                steps = 1 if event.num == 4 else -1
            elif aqua:
                steps = max(-4, min(4, event.delta)) / 4
            else:
                steps = event.delta / 120
            base = pending_zoom[0] if wheel_job is not None else zoom_percent
            target = min(800, max(25, base * 1.18 ** steps))
            if target == base:
                return "break"
            pending_zoom = (target, event.x, event.y)
            if wheel_job is None:
                wheel_job = canvas.after(16, apply_wheel_zoom)
            return "break"

        def cancel_wheel_zoom(event):
            if wheel_job is not None:
                canvas.after_cancel(wheel_job)

        active = None
        pan_mode = tk.BooleanVar(dialog)
        dragging = False

        def move(event):
            if dragging:
                canvas.scan_dragto(event.x, event.y, gain=1)
                return
            if active is not None:
                active["points"].append((min(1, max(0, canvas.canvasx(event.x) / max(1, w - 1))),
                                         min(1, max(0, canvas.canvasy(event.y) / max(1, h - 1)))))
                redraw()

        def begin(event):
            nonlocal active, dragging
            active = None
            dragging = pan_mode.get()
            if dragging:
                canvas.scan_mark(event.x, event.y)
                return
            try:
                size = width.get()
            except tk.TclError:
                return
            if 1 <= size <= 100 and 0 <= canvas.canvasx(event.x) < w and 0 <= canvas.canvasy(event.y) < h:
                active = {"radius": size / (2 * min(w, h)), "points": []}
                strokes.append((mode.get(), active))
                move(event)

        def end(_event):
            nonlocal active, dragging
            active = None
            dragging = False

        def undo():
            if strokes:
                strokes.pop()
                redraw()

        def clean():
            strokes.append({"轻度": 0.4, "标准": 0.75, "较强": 1.1}[rounding.get()])
            redraw()

        def save_edit():
            if not strokes:
                dialog.destroy()
                return
            edited = paint(original, strokes)
            if edited.getextrema()[0] >= 128:
                messagebox.showwarning("无法保存", "图片上至少要保留一些黑色笔画。", parent=dialog)
                return
            temporary = png.with_suffix(".edit.tmp")
            try:
                edited.save(temporary, format="PNG")
                temporary.replace(png)
            except OSError as exc:
                messagebox.showerror("保存失败", str(exc), parent=dialog)
                return
            finally:
                temporary.unlink(missing_ok=True)
            dialog.destroy()
            self.populate(path)
            self.status.set("修图已保存。请重新确认字形，再导出图片或 TTF。")

        ttk.Combobox(actions, textvariable=rounding, values=("轻度", "标准", "较强"),
                     width=4, state="readonly").pack(side="left", padx=(8, 0))
        for label, command in (("自动圆化笔锋", clean), ("撤销上一步", undo)):
            ttk.Button(actions, text=label, command=command).pack(side="left", padx=4)
        zoom_tools = ttk.LabelFrame(dialog, text="查看与移动", padding=6)
        zoom_tools.pack(before=viewport, fill="x", padx=8, pady=(0, 6))
        for label, command in (("缩小", lambda: set_zoom(zoom_percent // 2)),
                               ("放大", lambda: set_zoom(zoom_percent * 2)),
                               ("适应窗口", lambda: set_zoom(100))):
            ttk.Button(zoom_tools, text=label, command=command).pack(side="left", padx=4)
        ttk.Label(zoom_tools, textvariable=zoom_label).pack(side="left", padx=6)
        ttk.Checkbutton(zoom_tools, text="拖动画布", variable=pan_mode,
                        command=lambda: canvas.configure(cursor="fleur" if pan_mode.get() else "")).pack(side="left")
        footer = ttk.Frame(dialog, padding=(8, 0, 8, 8))
        footer.pack(fill="x")
        ttk.Button(footer, text="保存修图", command=save_edit, style="Primary.TButton").pack(side="right")
        ttk.Button(footer, text="取消", command=dialog.destroy).pack(side="right", padx=6)
        canvas.bind("<ButtonPress-1>", begin)
        canvas.bind("<B1-Motion>", move)
        canvas.bind("<ButtonRelease-1>", end)
        canvas.bind("<MouseWheel>", wheel_zoom)
        canvas.bind("<Button-4>", wheel_zoom)
        canvas.bind("<Button-5>", wheel_zoom)
        canvas.bind("<Destroy>", cancel_wheel_zoom)
        center_window(dialog, self.window)
        redraw()

    def approve(self):
        path = self.current
        png = self.available(path) if path else None
        character = self.character.get().strip()
        if not png:
            self.status.set("请先提取此字。")
            return False
        if len(character) != 1 or not character.isprintable():
            self.status.set("请输入一个字符作为字体中的输入字，例如「家」。")
            return False
        record = self.record(path)
        try:
            settings_match = self.strokes == record.get("strokes", []) and self.threshold.get() == record.get("threshold", 115)
        except tk.TclError:
            settings_match = False
        if not settings_match:
            self.status.set("涂抹范围或阈值已修改，请重新提取后再确认。")
            return False
        try:
            svg = ensure_vector(png)
        except (OSError, ValueError) as exc:
            messagebox.showerror("矢量轮廓生成失败", str(exc), parent=self.window)
            return False
        self.records[self.key(path)] = {
            **record, "source": path.stat().st_mtime_ns,
            "approved": png.stat().st_mtime_ns, "character": character,
            "vector": svg.relative_to(ORACLE).as_posix(),
            "vector_revision": sha256(svg.read_bytes()).hexdigest(),
        }
        self.records[self.key(path)].pop("draft", None)
        self.save()
        self.populate(path)
        self.listbox.focus_set()
        return True

    def unapprove(self):
        if self.current:
            self.record(self.current).pop("approved", None)
            self.save()
            self.populate(self.current)

    @staticmethod
    def export_paths(series):
        directory = ENCODING / series
        return directory / f"甲骨文 {series}.ttf", directory / "mapping.json"

    def series_data(self, series):
        rows, entries = [], []
        for path in self.groups.get(series, []):
            if not self.approved(path):
                continue
            char, png = self.record(path)["character"], self.available(path)
            svg = ensure_vector(png)
            rows.append((char, svg))
            entries.append({
                "输入字": char, "Unicode": f"U+{ord(char):04X}", "原图": self.key(path),
                "黑白图": png.relative_to(ORACLE).as_posix(), "黑白图版本": png.stat().st_mtime_ns,
                "字体放大比例": GLYPH_SCALE,
                "字形版本 ID": self.image_revision(png),
                "矢量图": svg.relative_to(ORACLE).as_posix(),
            })
        return rows, entries

    @staticmethod
    def image_revision(png):
        svg = ensure_vector(png)
        return sha256(f"{png.stat().st_mtime_ns}:".encode() + png.read_bytes() + svg.read_bytes()).hexdigest()

    def image_export_rows(self, series, extension):
        result = []
        for path in self.groups.get(series, []):
            if self.approved(path):
                png = self.available(path)
                name = path.relative_to(SOURCE / series).with_suffix(f".{extension}").as_posix()
                result.append({"原图": self.key(path), "文件": name, "字形版本 ID": self.image_revision(png)})
        names = [row["文件"].casefold() for row in result]
        if len(names) != len(set(names)):
            for row in result:
                row["文件"] = Path(row["原图"]).relative_to(series).as_posix() + f".{extension}"
        return result

    def image_export_status(self, series):
        total = len(self.groups.get(series, []))
        approved = sum(self.approved(path) for path in self.groups.get(series, []))
        count = f"{approved}/{total}（缺 {total - approved}）" if total else "0/0"
        labels = []
        for extension in ("svg", "png", "jpg"):
            directory = IMAGE_EXPORT / series / extension
            manifest = directory / f".export-{extension}.json"
            if not manifest.is_file():
                if any(directory.rglob(f"*.{extension}")):
                    labels.append(f"{extension.upper()} 待重新导出 · {count}")
                continue
            try:
                previous = json.loads(manifest.read_text(encoding="utf-8"))
                current = self.image_export_rows(series, extension)
                fresh = previous["图片"] == current and all((directory / row["文件"]).is_file() for row in current)
            except (OSError, ValueError, KeyError, TypeError):
                fresh = False
            labels.append(f"{extension.upper()} {'已导出' if fresh else '有更新'} · {count}")
        return " / ".join(labels) or f"未导出 · 可导出 {count}"

    def series_status(self, series, font, mapping):
        total = len(self.groups.get(series, []))
        approved = sum(self.approved(path) for path in self.groups.get(series, []))
        count = f"{approved}/{total}（缺 {total - approved}）" if total else "0/0"
        if not font.is_file():
            return f"未导出 · 可导出 {count}"
        if series not in self.groups:
            return "已导出 · 无源图"
        try:
            previous = json.loads(mapping.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return f"已导出 · 编码表不可用 · {count}"
        _, current = self.series_data(series)
        # The scale used for a previous export does not change its source image version.
        previous = [{k: v for k, v in row.items() if k != "字体放大比例"} for row in previous]
        current = [{k: v for k, v in row.items() if k != "字体放大比例"} for row in current]
        if previous == current:
            return f"已导出 · {count}"
        # Accept exports made before the encoding table included image revisions.
        legacy = [{key: value for key, value in row.items() if key != "黑白图版本"} for row in current]
        if previous == legacy and all(row["黑白图版本"] <= font.stat().st_mtime_ns for row in current):
            return f"已导出 · {count}"
        return f"已导出 · 有更新 · {count}"

    def refresh_export_status(self):
        series = self.series.get()
        self.export_status.set(self.series_status(series, *self.export_paths(series)) if series else "")
        if self.library:
            self.refresh_library()

    @staticmethod
    def publish(font, mapping, entries_for_font):
        font.parent.mkdir(parents=True, exist_ok=True)
        staged_font = font.with_suffix(".tmp")
        staged_mapping = mapping.with_suffix(".tmp")
        try:
            entries = entries_for_font(staged_font)
            staged_mapping.write_text(json.dumps(entries, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            staged_font.replace(font)
            staged_mapping.replace(mapping)
            return len(entries)
        finally:
            staged_font.unlink(missing_ok=True)
            staged_mapping.unlink(missing_ok=True)

    def export(self, series):
        if not series:
            return
        rows, entries = self.series_data(series)
        if not rows:
            self.library_status.set("请先在主工作台确认至少一张已生成的图片。")
            return
        family = f"甲骨文 {series}"
        glyph_scale = self.read_glyph_scale()
        if glyph_scale is None:
            self.library_status.set(self.status.get())
            return
        font, mapping = self.export_paths(series)
        overwrite = font.exists() or mapping.exists()
        source_count = len(self.groups.get(series, []))
        summary = f"本次导出 {len(rows)} / {source_count} 个已确认字形。"
        if overwrite and not messagebox.askokcancel(
            "覆盖系列字体", f"「{series}」已有导出文件。是否覆盖？\n{summary}", parent=self.library
        ):
            return
        if not overwrite and len(rows) != source_count and not messagebox.askokcancel(
            "导出已确认字形", summary, parent=self.library
        ):
            return

        def generate(staged):
            build_font(rows, family, staged, glyph_scale)
            return [dict(entry, **{"字体放大比例": glyph_scale}) for entry in entries]

        def done(count):
            self.refresh_export_status()
            self.library_status.set(f"导出成功。{count} 个字形已写入 {font}。")

        self.library_status.set(f"正在导出「{series}」TTF…")
        self.run(f"正在导出「{series}」…", lambda: self.publish(font, mapping, generate), done, parent=self.library)

    def export_image_paths(self, series, image_format):
        extension = image_format.lower()
        return IMAGE_EXPORT / series / extension, extension

    def choose_image_settings(self, parent):
        dialog = tk.Toplevel(parent)
        dialog.title("导出图片")
        dialog.transient(parent)
        dialog.grab_set()
        panel = ttk.Frame(dialog, padding=16)
        panel.pack(fill="both", expand=True)
        ttk.Label(panel, text="选择图片格式和尺寸", style="Title.TLabel").grid(
            row=0, column=0, columnspan=2, sticky="w", pady=(0, 12))
        image_format = tk.StringVar(dialog, value=self.image_format.get())
        pixels = tk.IntVar(dialog, value=self.image_pixels.get())
        ttk.Label(panel, text="图片格式").grid(row=1, column=0, sticky="w", pady=5)
        ttk.Combobox(panel, textvariable=image_format, values=("SVG", "PNG", "JPG"),
                     state="readonly", width=10).grid(row=1, column=1, sticky="w", pady=5)
        ttk.Label(panel, text="最长边像素").grid(row=2, column=0, sticky="w", pady=5)
        size_control = ttk.Spinbox(panel, from_=128, to=4096, increment=128, width=10,
                                  textvariable=pixels)
        size_control.grid(row=2, column=1, sticky="w", pady=5)
        ttk.Label(panel, text="SVG 保留矢量曲线；像素设置仅用于 PNG、JPG。").grid(
            row=3, column=0, columnspan=2, sticky="w", pady=5)

        def update_size_control(*_):
            size_control.configure(state="disabled" if image_format.get() == "SVG" else "normal")

        image_format.trace_add("write", update_size_control)
        update_size_control()
        result = []

        def accept():
            selected = image_format.get().strip().upper()
            try:
                size = 1000 if selected == "SVG" else pixels.get()
            except tk.TclError:
                return
            if selected not in {"SVG", "PNG", "JPG"} or not 128 <= size <= 4096:
                messagebox.showerror("设置无效", "请选择 SVG、PNG 或 JPG，像素请输入 128 到 4096。", parent=dialog)
                return
            self.image_format.set(selected)
            self.image_pixels.set(size)
            result.append((selected.lower(), size))
            dialog.destroy()

        buttons = ttk.Frame(panel)
        buttons.grid(row=4, column=0, columnspan=2, sticky="e", pady=(14, 0))
        ttk.Button(buttons, text="取消", command=dialog.destroy).pack(side="right")
        ttk.Button(buttons, text="继续导出", command=accept,
                   style="Primary.TButton").pack(side="right", padx=6)
        dialog.bind("<Return>", lambda _: accept())
        dialog.bind("<Escape>", lambda _: dialog.destroy())
        center_window(dialog, parent)
        dialog.wait_window()
        return result[0] if result else None

    def image_export_exists(self, series, image_format):
        directory, extension = self.export_image_paths(series, image_format)
        return directory.is_dir() and (
            any(directory.rglob(f"*.{extension}")) or
            (directory / f".export-{extension}.json").is_file())

    def export_images_for_series(self, series, image_format, pixels, glyph_scale):
        output_dir, extension = self.export_image_paths(series, image_format)
        output_dir.mkdir(parents=True, exist_ok=True)
        rows = self.image_export_rows(series, extension)
        manifest = output_dir / f".export-{extension}.json"
        with TemporaryDirectory(dir=output_dir) as staging:
            staged_manifest = Path(staging) / "manifest.json"
            for row in rows:
                destination = Path(staging) / row["文件"]
                destination.parent.mkdir(parents=True, exist_ok=True)
                svg = ensure_vector(self.available(SOURCE / row["原图"]))
                export_glyph_image(svg, destination, image_format, pixels, glyph_scale)
            staged_manifest.write_text(json.dumps({"图片": rows, "最长边": pixels, "放大比例": glyph_scale},
                                                   ensure_ascii=False, indent=2), encoding="utf-8")
            for row in rows:
                destination = output_dir / row["文件"]
                destination.parent.mkdir(parents=True, exist_ok=True)
                (Path(staging) / row["文件"]).replace(destination)
            staged_manifest.replace(manifest)
        return len(rows), output_dir

    def export_images(self, series=None, settings=None, confirm=True):
        parent = self.library if series is not None else self.window
        series = series or self.series.get()
        settings = settings or self.choose_image_settings(parent)
        if not series or settings is None:
            return
        image_format, pixels = settings
        glyph_scale = self.read_glyph_scale()
        if glyph_scale is None:
            return
        count = sum(self.approved(path) for path in self.groups.get(series, []))
        if not count:
            self.status.set("请至少确认一个字形再导出图片。")
            if parent is self.library:
                self.library_status.set(self.status.get())
            return
        has_old = self.image_export_exists(series, image_format)
        if confirm and has_old and not messagebox.askokcancel(
            "覆盖图片导出", f"「{series}」的 {image_format.upper()} 图片已经存在。是否覆盖？",
            parent=parent):
            return
        if confirm and not has_old and not messagebox.askokcancel(
            "导出系列图片", f"将导出 {count} 个字形为 {image_format.upper()}（{pixels}×{pixels}）。",
            parent=parent):
            return

        def done(result):
            exported, output_dir = result
            self.refresh_export_status()
            self.status.set(f"图片导出成功。{exported} 个文件已写入 {output_dir}。")
            if parent is self.library:
                self.library_status.set(self.status.get())

        self.run(f"正在导出「{series}」图片…",
                 lambda: self.export_images_for_series(series, image_format, pixels, glyph_scale), done, parent=parent)

    def exported_fonts(self):
        if not ENCODING.is_dir():
            return []
        fonts = []
        for folder in sorted(ENCODING.iterdir()):
            font, mapping = self.export_paths(folder.name)
            if font.is_file():
                fonts.append((folder.name, font, mapping))
        return fonts

    def open_library(self):
        if not self.library:
            self.library = tk.Toplevel(self.window)
            self.library.configure(background="#f4f1eb")
            self.library.title("甲骨文总工作台")
            self.library.geometry("1140x470")
            self.library.protocol("WM_DELETE_WINDOW", self.library.withdraw)
            panel = ttk.Frame(self.library, padding=16)
            panel.pack(expand=True, fill="both")
            ttk.Label(panel, text="系列与导出", style="Title.TLabel").pack(anchor="w", pady=(0, 8))
            table = ttk.Frame(panel)
            table.pack(expand=True, fill="both")
            self.font_list = ttk.Treeview(table, columns=("series", "images", "exports", "status", "image_export",
                                                          "font_export", "image_folder", "font_folder"),
                                          show="headings", selectmode="browse")
            for column, heading, width in (
                ("series", "系列", 110), ("images", "内部已确认字形", 215), ("exports", "图片导出状态", 225),
                ("status", "TTF 状态", 135), ("image_export", "图片操作", 90), ("font_export", "字体操作", 90),
                ("image_folder", "图片目录", 95), ("font_folder", "字体目录", 90),
            ):
                self.font_list.heading(column, text=heading)
                self.font_list.column(column, width=width)
            scrollbar = ttk.Scrollbar(table, orient="vertical", command=self.font_list.yview)
            scrollbar.pack(side="right", fill="y")
            self.font_list.configure(yscrollcommand=scrollbar.set)
            self.font_list.pack(side="left", expand=True, fill="both")
            self.font_list.tag_configure("alternate", background="#f1f5ef")
            self.font_list.bind("<ButtonRelease-1>", self.library_row_action)
            self.font_list.bind("<Motion>", self.library_row_hover)
            self.font_list.bind("<Leave>", lambda _: self.font_list.configure(cursor=""))
            actions = ttk.LabelFrame(panel, text="全部系列与总集", padding=5)
            actions.pack(fill="x", pady=(0, 8))
            self.button(actions, "从已确认图片生成总集 TTF", self.export_total_from_images, primary=True)
            self.button(actions, "导出全部系列图片", self.export_all_images)
            self.button(actions, "打开图片导出目录", lambda: self.open_library_directory(IMAGE_EXPORT))
            self.button(actions, "打开 TTF 总目录", lambda: self.open_library_directory(ENCODING))
            ttk.Label(panel, textvariable=self.library_status, wraplength=800, style="Status.TLabel").pack(fill="x")
            center_window(self.library, self.window)
        self.refresh_library()
        self.library.deiconify()
        self.library.lift()

    def refresh_library(self):
        selected = self.font_list.selection()
        self.font_list.delete(*self.font_list.get_children())
        fonts = self.exported_fonts()
        for index, series in enumerate(sorted(set(self.groups) | {name for name, _, _ in fonts})):
            paths = self.groups.get(series, [])
            generated = sum(bool(self.available(path)) for path in paths)
            confirmed = sum(self.approved(path) for path in paths)
            images = "已生成" if generated == len(paths) and paths else "部分生成" if generated else "未生成" if paths else "无源图"
            font, mapping = self.export_paths(series)
            self.font_list.insert("", "end", iid=series, tags=("alternate",) if index % 2 else (), values=(
                series, f"{images} · {generated}/{len(paths)} 张 · 已确认 {confirmed} 张",
                self.image_export_status(series), self.series_status(series, font, mapping),
                "▶ 导出图片", "▶ 导出 TTF", "📁 图片文件夹", "📁 TTF 文件夹",
            ))
        if selected and self.font_list.exists(selected[0]):
            self.font_list.selection_set(selected[0])
        total = ENCODING / "甲骨文总集.ttf"
        total_map = ENCODING / "总集映射.json"
        if total.is_file():
            total_detail = f"总字体已生成，{total.stat().st_size // 1024} KB"
        else:
            total_detail = "总字体尚未生成"
        self.library_status.set(
            f"已确认 SVG 轮廓是图片和 TTF 的共同来源。找到 {len(fonts)} 个系列 TTF。{total_detail}。\n"
            f"总字体路径：{total}\n映射表：{total_map}"
        )

    def library_row_hover(self, event):
        action = (self.font_list.identify_region(event.x, event.y) == "cell"
                  and self.font_list.identify_column(event.x) in ("#5", "#6", "#7", "#8"))
        self.font_list.configure(cursor="hand2" if action and not self.busy else "")

    def library_row_action(self, event):
        if self.busy or self.font_list.identify_region(event.x, event.y) != "cell":
            return
        series = self.font_list.identify_row(event.y)
        if not series:
            return
        column = self.font_list.identify_column(event.x)
        if column == "#5":
            self.export_images(series)
        elif column == "#6":
            self.export(series)
        elif column == "#7":
            directory = IMAGE_EXPORT / series
            self.open_library_directory(directory if directory.is_dir() else ORACLE / series)
        elif column == "#8":
            self.open_library_directory(ENCODING / series)

    def open_library_directory(self, directory):
        if not directory.is_dir():
            self.library_status.set("该目录还未生成，请先提取图片或完成相应的导出。")
            return
        try:
            if sys.platform == "win32":
                os.startfile(directory)
            else:
                subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", str(directory)])
        except OSError as exc:
            self.library_status.set(f"无法打开目录：{exc}")

    def merge_exported(self):
        fonts = self.exported_fonts()
        if not fonts:
            self.library_status.set("请先导出至少一个系列字体。")
            return
        changed = [series for series, font, mapping in fonts if self.series_status(series, font, mapping) == "已导出 · 有更新"]
        if changed and not messagebox.askokcancel(
            "系列有更新", f"「{'、'.join(changed)}」有尚未导出的改动。是否使用这些系列已经导出的版本？",
            parent=self.library,
        ):
            return
        font, mapping = ENCODING / "甲骨文总集.ttf", ENCODING / "总集映射.json"
        if (font.exists() or mapping.exists()) and not messagebox.askokcancel(
            "覆盖总字体", "甲骨文总集已导出。是否覆盖总字体和映射表？", parent=self.library
        ):
            return
        self.library_status.set("正在合并已导出的系列字体…")

        def done(count):
            self.refresh_library()
            self.library_status.set(f"合并成功。{len(fonts)} 个系列、{count} 个字形已写入 {font}。")
            self.status.set("甲骨文总集导出成功。")

        sources = [(series, path) for series, path, _ in fonts]
        self.run("正在合并系列字体…",
                 lambda: self.publish(font, mapping, lambda staged: merge_fonts(sources, "甲骨文总集", staged)),
                 done, parent=self.library)

    def export_total_from_images(self):
        sources = [(series, self.series_data(series)[0]) for series in sorted(self.groups)]
        sources = [(series, rows) for series, rows in sources if rows]
        if not sources:
            self.library_status.set("请先确认至少一个字形。")
            return
        scale = self.read_glyph_scale()
        if scale is None:
            self.library_status.set(self.status.get())
            return
        font, mapping = ENCODING / "甲骨文总集.ttf", ENCODING / "总集映射.json"
        if (font.exists() or mapping.exists()) and not messagebox.askokcancel(
            "覆盖总字体", "是否覆盖现有总集 TTF 和映射表？", parent=self.library
        ):
            return

        def generate(staged):
            with TemporaryDirectory() as folder:
                fonts = []
                for index, (series, rows) in enumerate(sources):
                    series_font = Path(folder) / f"{index}.ttf"
                    build_font(rows, series, series_font, scale)
                    fonts.append((series, series_font))
                return merge_fonts(fonts, "甲骨文总集", staged)

        def done(count):
            self.refresh_library()
            self.library_status.set(f"已从确认图片生成总集，包含 {len(sources)} 个系列、{count} 个字形。\n{font}")

        self.library_status.set("正在从已确认图片生成总集…")
        self.run("正在生成总集 TTF…", lambda: self.publish(font, mapping, generate),
                 done, parent=self.library)

    def export_all_images(self):
        settings = self.choose_image_settings(self.library)
        if settings is None:
            return
        image_format, pixels = settings
        glyph_scale = self.read_glyph_scale()
        if glyph_scale is None:
            return
        series = [name for name, paths in self.groups.items() if any(self.approved(path) for path in paths)]
        if not series:
            self.library_status.set("请先扫描并确认至少一个系列字形。")
            return
        has_old = any(self.image_export_exists(name, image_format) for name in series)
        if has_old and not messagebox.askokcancel(
            "覆盖图片导出", f"已有系列存在 {image_format.upper()} 图片。是否覆盖这些系列的导出？",
            parent=self.library):
            return
        if not messagebox.askokcancel(
            "导出全部系列图片", f"将导出 {len(series)} 个系列为 {image_format.upper()}（{pixels}×{pixels}）。",
            parent=self.library,
        ):
            return

        def done(total):
            self.refresh_library()
            self.library_status.set(f"图片导出成功。共 {total} 个文件已写入 {IMAGE_EXPORT}。")

        self.run("正在导出全部系列图片…",
                 lambda: sum(self.export_images_for_series(name, image_format, pixels, glyph_scale)[0] for name in series),
                 done, parent=self.library)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--self-test"]:
        with TemporaryDirectory() as folder:
            root = Path(folder)
            sample = root / "sample.png"
            image = Image.new("L", (128, 128), 255)
            image.paste(0, (40, 20, 80, 100))
            round_stroke_edges(image, 0.75).save(sample)
            svg = ensure_vector(sample)
            export_glyph_image(svg, root / "export.svg")
            export_glyph_image(svg, root / "export.png", "png", 512)
            build_font([("刀", svg)], "Oracle Workbench Test", root / "sample.ttf")
            with ZipFile(root / "test.zip", "w") as archive:
                archive.write(sample, "动物/字.png")
            Workbench.unpack_with_tool(root / "test.zip", root / "zip-test")
            assert (root / "zip-test" / "动物" / "字.png").read_bytes() == sample.read_bytes()
            tool = Workbench.archive_tool()
            subprocess.run([str(tool), "a", str(root / "test.7z"), str(sample)], check=True,
                           capture_output=True)
            Workbench.unpack_with_tool(root / "test.7z", root / "7z-test")
            assert (root / "7z-test" / "sample.png").read_bytes() == sample.read_bytes()
            if len(sys.argv) > 2:
                Workbench.unpack_with_tool(Path(sys.argv[2]), root / "rar-test")
                assert (root / "rar-test" / "stest1.txt").stat().st_size == 2048
                assert (root / "rar-test" / "stest2.txt").stat().st_size == 2048
        print(f"Self-test passed ({APP_VERSION}). Project data directory: {ROOT}")
        raise SystemExit(0)
    window = tk.Tk()
    Workbench(window)
    window.mainloop()
