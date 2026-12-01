import base64
import io
import json
import math
import os
import time
import tkinter as tk
from tkinter import ttk, messagebox, filedialog

from PIL import Image, ImageDraw, ImageTk


BG = "#11161d"
PANEL = "#1a222c"
CANVAS = "#101820"
GRID = "#263542"
TEXT = "#e8eef5"
MUTED = "#9aaaba"
ACCENT = "#63d2d6"
ISO_RATIO = 0.5
Z_SCALE = 48 / 42  # z 轴不受校准影响：1 格高的屏幕长度恒为 48px（基准缩放 u=42）


def shade(hex_color, factor):
    """基色明暗：factor > 1 提亮，< 1 压暗，用于顶/左/右三个面。"""
    value = hex_color.lstrip("#")
    r, g, b = (int(value[i:i+2], 16) for i in (0, 2, 4))
    clamp = lambda n: max(0, min(255, round(n * factor)))
    return "#{:02x}{:02x}{:02x}".format(clamp(r), clamp(g), clamp(b))


def square_to_iso(source, ex, ey):
    """俯视正方形 → 等距平行四边形：按当前网格轴向量做仿射变换（同网页版 squareToIso）。"""
    if source.width != source.height:
        raise ValueError("俯视素材必须是正方形")
    source = source.convert("RGBA")
    w1 = ex[0] - ey[0]      # 单格平行四边形屏幕宽
    h1 = ex[1] + ey[1]      # 单格平行四边形屏幕高
    k = source.width / w1   # 输出宽度=源图宽，保留分辨率
    det = ex[0] * ey[1] - ey[0] * ex[1]
    size = source.width
    m = size / (k * det)
    # 网页 setTransform(ex0*k, ex1*k, ey0*k, ey1*k, -ey0*k, 0) 的逆映射（PIL AFFINE 数据为输出→输入，单位为源图像素）
    return source.transform(
        (source.width, max(2, round(h1 * k))),
        Image.Transform.AFFINE,
        (m * ey[1], -m * ey[0], size * ey[0] * ey[1] / det,
         -m * ex[1], m * ex[0], -size * ex[1] * ey[0] / det),
        resample=Image.Resampling.BICUBIC,
        fillcolor=(0, 0, 0, 0),
    )


def item_bounds(item):
    n = item.get("n", 1)
    return item["x"], item["y"], item.get("w", n), item.get("d", n)


def presets_path():
    base = os.environ.get("APPDATA") or os.path.expanduser("~")
    return os.path.join(base, "OrthogonalMapStudio", "presets.json")


def load_presets():
    try:
        with open(presets_path(), encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


def save_presets_file(presets):
    try:
        os.makedirs(os.path.dirname(presets_path()), exist_ok=True)
        with open(presets_path(), "w", encoding="utf-8") as handle:
            json.dump(presets, handle, ensure_ascii=False)
    except OSError:
        pass


def cube_tmpl_path():
    base = os.environ.get("APPDATA") or os.path.expanduser("~")
    return os.path.join(base, "OrthogonalMapStudio", "cubetmpl.json")


def load_cube_tmpl():
    try:
        with open(cube_tmpl_path(), encoding="utf-8") as handle:
            data = json.load(handle)
        if isinstance(data, dict) and all(k in data for k in ("angX", "angY", "lenX", "lenY", "zpx")):
            return data
    except (OSError, ValueError):
        pass
    return None


def save_cube_tmpl(data):
    try:
        os.makedirs(os.path.dirname(cube_tmpl_path()), exist_ok=True)
        with open(cube_tmpl_path(), "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False)
    except OSError:
        pass


def detect_cube_corners(image):
    """方块轮廓六顶点：黑底/透明底剔除后，取六个方向的极值点（并列取均值）。
    顶 T / 右上 UR / 右下 LR / 底 B / 左下 LL / 左上 UL。"""
    rgba = image.convert("RGBA")
    width, height = rgba.size
    pixels = rgba.load()
    metrics = {"T": lambda x, y: -y, "B": lambda x, y: y,
               "UL": lambda x, y: -x, "LR": lambda x, y: x,
               "UR": lambda x, y: x - y, "LL": lambda x, y: y - x}
    state = {key: [None, 0.0, 0.0, 0] for key in metrics}
    for y in range(height):
        for x in range(width):
            r, g, b, a = pixels[x, y]
            if a <= 16 or r + g + b <= 60:
                continue
            for key, fn in metrics.items():
                v = fn(x, y)
                best = state[key]
                if best[0] is None or v > best[0] + 1e-9:
                    best[0] = v
                    best[1], best[2], best[3] = x, y, 1
                elif abs(v - best[0]) < 1e-9:
                    best[1] += x
                    best[2] += y
                    best[3] += 1
    corners = {key: (v[1] / v[3], v[2] / v[3]) for key, v in state.items() if v[0] is not None}
    return corners if len(corners) == 6 else None


def depth_sort(items):
    """按占地包围盒的前后关系拓扑排序；索引保证同深度时顺序稳定。"""
    count = len(items)
    outgoing = [set() for _ in items]
    indegree = [0] * count

    for i in range(count):
        ax, ay, aw, ad = item_bounds(items[i])
        for j in range(i + 1, count):
            bx, by, bw, bd = item_bounds(items[j])
            a_behind = ax + aw <= bx or ay + ad <= by
            b_behind = bx + bw <= ax or by + bd <= ay
            if a_behind == b_behind:
                continue
            before, after = (i, j) if a_behind else (j, i)
            if after not in outgoing[before]:
                outgoing[before].add(after)
                indegree[after] += 1

    def stable_key(index):
        x, y, w, d = item_bounds(items[index])
        ground = items[index].get("kind") in ("平面", "贴图")
        return x + y + w + d, 0 if ground else 1, x, index

    ready = [i for i, degree in enumerate(indegree) if degree == 0]
    ordered = []
    while ready:
        current = min(ready, key=stable_key)
        ready.remove(current)
        ordered.append(current)
        for following in outgoing[current]:
            indegree[following] -= 1
            if indegree[following] == 0:
                ready.append(following)

    if len(ordered) < count:
        remaining = set(range(count)) - set(ordered)
        ordered.extend(sorted(remaining, key=stable_key))
    return [items[index] for index in ordered]


class IsoEditor(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("正交地图 · 形体工坊")
        self.geometry("1120x820")
        self.minsize(900, 680)
        self.configure(bg=BG)
        self.unit = 42
        self.z_scale = Z_SCALE
        # 轴向量（轴角公式）：ang=与水平线夹角（弧度），len=单位 u 的屏幕长度系数
        # axis_x=世界 +x（屏幕右下），axis_y=世界 +y（屏幕左下，绘制时 x 取负）
        # 默认网格：轴角 30° → 单格长 = (1−30/90)×48 = 32px（z 48px 的 2/3），z 恒 48px
        self.axis_x = {"ang": math.radians(30), "len": 32 / 42}
        self.axis_y = {"ang": math.radians(30), "len": 32 / 42}
        self.last_axes = None
        self.item_color = "#5b9da6"
        self.items = []
        self.assets = []
        self.active_asset = None
        self.builds = []
        self.active_build = None
        self.cube_axes = None  # 方块模板轴数据 {angX, angY, lenX, lenY, zpx}，「应用到网格」时保存
        self.photo_cache = {}
        self.build_photo = {}
        self._build_thumb_refs = []
        self.pan = [0.0, 0.0]
        self.panning = False
        self.pan_start = None
        self.painting = False
        self.painted = None
        self.presets = load_presets()
        self.active_preset = None
        self.mode = tk.StringVar(value="")
        self.size = tk.StringVar(value="1 × 1")
        self.asset_name = tk.StringVar()
        self.height = tk.StringVar(value="1")
        self.plane_n = tk.StringVar(value="10")
        self.build_fw = tk.StringVar(value="1")
        self.build_fd = tk.StringVar(value="2")
        self.build_fpw = tk.StringVar(value="")
        self.build_ax = tk.StringVar(value="0")
        self.build_ay = tk.StringVar(value="0")
        self.status = tk.StringVar(value="选择右侧形体，然后在画布上点击放置")
        self._style()
        self._build()
        self.canvas.bind("<Configure>", lambda _e: self.redraw())
        self.canvas.bind("<Button-1>", self.start_paint)
        self.canvas.bind("<B1-Motion>", self.motion_paint)
        self.canvas.bind("<ButtonRelease-1>", self.end_paint)
        self.canvas.bind("<Button-2>", self.start_pan)
        self.canvas.bind("<B2-Motion>", self.motion_pan)
        self.canvas.bind("<ButtonRelease-2>", self.end_pan)
        self.canvas.bind("<Button-3>", self.delete_at)
        self.canvas.bind("<MouseWheel>", self.wheel_zoom)
        self.bind("<F11>", self.toggle_fullscreen)
        self.bind("<Escape>", lambda _e: self.attributes("-fullscreen", False))
        self.bind("<Control-z>", lambda _e: self.undo())
        self.redraw()

    def toggle_fullscreen(self, _event=None):
        self.attributes("-fullscreen", not self.attributes("-fullscreen"))

    def set_mode(self, kind):
        self.mode.set(kind)
        self.update_sizes()

    # ---------- 预设系统：默认空栏只有「＋ 新建预设」，卡片持久化到 %APPDATA%/OrthogonalMapStudio/presets.json ----------

    def preset_title(self, preset):
        kind = preset.get("kind", "平面")
        if kind == "立方体":
            return f"立方体 {preset.get('n', 1)} × {preset.get('n', 1)} × {preset.get('h', 1)}"
        if kind in ("树", "建筑"):
            return kind
        return f"{kind} {preset.get('n', 1)} × {preset.get('n', 1)}"

    def render_preset_chips(self):
        if not hasattr(self, "preset_chips"):
            return
        for child in self.preset_chips.winfo_children():
            child.destroy()
        self._preset_thumb_refs = []
        for index, preset in enumerate(self.presets):
            photo = self._preset_thumb_photo(preset)
            self._preset_thumb_refs.append(photo)
            prefix = "● " if index == self.active_preset else ""
            chip = tk.Button(self.preset_chips, text=f"{prefix}{preset.get('name', '预设')}",
                             image=photo, compound="top",
                             command=lambda idx=index: self.activate_preset(idx),
                             bg=preset.get("color") or ACCENT, fg="#0d141b",
                             activebackground="#347d85", activeforeground="white",
                             relief="flat", bd=0, cursor="hand2", padx=10, pady=4,
                             font=("Microsoft YaHei UI", 10))
            chip.pack(side="left", padx=(8, 0), pady=8)
            chip.bind("<Button-3>", lambda _e, idx=index: self.delete_preset(idx))
            chip.bind("<Double-Button-1>", lambda _e, idx=index: self.on_new_preset(idx))
        add = tk.Button(self.preset_chips, text=" ＋ 新建预设 ", command=self.on_new_preset,
                        bg="#222d39", fg=TEXT, activebackground="#2a3846",
                        relief="flat", bd=0, cursor="hand2", padx=12, pady=8,
                        font=("Microsoft YaHei UI", 10))
        add.pack(side="left", padx=(8, 0), pady=8)

    def _preset_thumb_photo(self, preset, w=34, h=24):
        """卡片缩略图：贴图/建筑用素材图，其余按预设颜色画等距小示意图。"""
        kind = preset.get("kind", "平面")
        color = preset.get("color") or ("#3f8f5f" if kind == "树" else "#5b9da6")
        img = None
        if kind == "地面贴图":
            asset = preset.get("asset")
            if asset is not None and 0 <= asset < len(self.assets):
                img = self.assets[asset]["image"].convert("RGBA").resize((w, h))
        elif kind == "建筑":
            build = preset.get("build")
            if build is not None and 0 <= build < len(self.builds):
                src = self.builds[build]["image"].convert("RGBA")
                k = min(w / src.width, h / src.height)
                img = src.resize((max(1, round(src.width * k)), max(1, round(src.height * k))))
        if img is None:
            img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
            draw = ImageDraw.Draw(img)
            cx, cy = w / 2, h / 2 + 2

            def hx(c):
                c = c.lstrip("#")
                return tuple(int(c[i:i + 2], 16) for i in (0, 2, 4)) + (255,)

            def pt(a, b, z=0):
                return (cx + (a - b) * 10 * math.cos(math.radians(30)),
                        cy + (a + b) * 10 * math.sin(math.radians(30)) - z * 11)

            if kind == "立方体":
                draw.polygon([pt(0, 1), pt(1, 1), pt(1, 1, 1), pt(0, 1, 1)], fill=hx(shade(color, .72)))
                draw.polygon([pt(1, 0), pt(1, 1), pt(1, 1, 1), pt(1, 0, 1)], fill=hx(shade(color, .48)))
                draw.polygon([pt(0, 0, 1), pt(1, 0, 1), pt(1, 1, 1), pt(0, 1, 1)], fill=hx(shade(color, 1.12)))
            elif kind == "树":
                draw.rectangle([cx - 1.5, cy + 3, cx + 1.5, cy + 11], fill=hx("#76543b"))
                draw.ellipse([cx - 8, cy - 9, cx + 8, cy + 5], fill=hx(color))
            else:
                draw.polygon([pt(0, 0), pt(1, 0), pt(1, 1), pt(0, 1)], fill=hx(shade(color, 1.12)))
        return ImageTk.PhotoImage(img)

    def activate_preset(self, index):
        if not (0 <= index < len(self.presets)):
            return
        preset = self.presets[index]
        self.active_preset = index
        kind = preset.get("kind", "平面")
        self.mode.set(kind)
        self.update_sizes()
        n = preset.get("n")
        if n is not None and kind not in ("树", "建筑"):
            label = f"{n} × {n} × {n}" if kind == "立方体" else f"{n} × {n}"
            values = list(self.sizebox.cget("values") or [])
            if label not in values:
                values.append(label)
            self.sizebox.configure(values=values)
            self.size.set(label)
        if kind == "立方体":
            self.height.set(f"{preset.get('h', 1):g}")
        color = preset.get("color") or "#5b9da6"
        self.item_color = color
        self.color_btn.configure(bg=color, activebackground=color)
        if kind == "地面贴图":
            asset = preset.get("asset")
            if asset is not None and 0 <= asset < len(self.assets):
                self.active_asset = asset
                self.asset_name.set(self.assets[asset]["name"])
                self.update_asset_thumb()
        if kind == "建筑":
            build = preset.get("build")
            if build is not None and 0 <= build < len(self.builds):
                self.active_build = build
                self.update_build_ui()
        self.render_preset_chips()
        self.status.set(f"当前预设：{preset.get('name', '预设')}（{self.preset_title(preset)}）"
                        f"· 左键放置，右键卡片删除")

    def delete_preset(self, index):
        if not (0 <= index < len(self.presets)):
            return
        name = self.presets[index].get("name", "预设")
        del self.presets[index]
        if self.active_preset == index:
            self.active_preset = None
        elif self.active_preset is not None and self.active_preset > index:
            self.active_preset -= 1
        save_presets_file(self.presets)
        self.render_preset_chips()
        self.status.set(f"已删除预设「{name}」")

    def on_new_preset(self, edit_index=None):
        src = self.presets[edit_index] if edit_index is not None and 0 <= edit_index < len(self.presets) else None
        dlg = tk.Toplevel(self)
        dlg.title(("编辑预设 · " + src["name"]) if src else "新建预设")
        dlg.configure(bg="#10161e")
        dlg.resizable(False, False)
        dlg.transient(self)

        body = tk.Frame(dlg, bg="#10161e")
        body.pack(fill="both", expand=True, padx=18, pady=14)

        preview = tk.Canvas(body, width=180, height=130, bg="#0d141b",
                            relief="flat", highlightthickness=1,
                            highlightbackground="#2a3846")
        preview.pack()
        row = tk.Frame(body, bg="#10161e")
        row.pack(fill="x", pady=(12, 2))
        tk.Label(row, text="名称", fg="#c8d3de", bg="#10161e",
                 font=("Microsoft YaHei UI", 9)).pack(side="left", padx=(0, 6))
        name_var = tk.StringVar(value=src["name"] if src else f"预设 {len(self.presets) + 1}")
        tk.Entry(row, textvariable=name_var, width=16, bg="#1a2430", fg=TEXT,
                 relief="flat", justify="center", insertbackground=TEXT,
                 font=("Microsoft YaHei UI", 9)).pack(side="left", ipady=3)
        row2 = tk.Frame(body, bg="#10161e")
        row2.pack(fill="x", pady=(8, 2))
        tk.Label(row2, text="类型", fg="#c8d3de", bg="#10161e",
                 font=("Microsoft YaHei UI", 9)).pack(side="left", padx=(0, 6))
        kind_var = tk.StringVar(value=src["kind"] if src else "平面")
        kindbox = ttk.Combobox(row2, textvariable=kind_var, width=10, state="readonly",
                               values=["平面", "立方体", "树", "建筑", "地面贴图"])
        kindbox.pack(side="left")

        dyn = tk.Frame(body, bg="#10161e")
        dyn.pack(fill="x", pady=(8, 2))
        holders = {}

        def refresh(_event=None):
            for child in dyn.winfo_children():
                child.destroy()
            holders.clear()
            kind = kind_var.get()
            self._draw_preset_preview(preview, kind)

            def cap(text):
                tk.Label(dyn, text=text, fg="#c8d3de", bg="#10161e",
                         font=("Microsoft YaHei UI", 9)).pack(side="left", padx=(14, 6))

            if kind in ("平面", "立方体", "地面贴图"):
                cap("占地")
                n_var = tk.StringVar(value=str(src["n"]) if src and src.get("n") else "1")
                holders["n"] = n_var
                tk.Spinbox(dyn, textvariable=n_var, from_=1, to=16, increment=1,
                           width=5, bg="#1a2430", fg=TEXT, relief="flat", justify="center",
                           insertbackground=TEXT, buttonbackground="#223140").pack(side="left", ipady=3)
            if kind == "立方体":
                cap("高度")
                h_var = tk.StringVar(value=f"{src['h']:g}" if src and src.get("h") else "1")
                holders["h"] = h_var
                tk.Spinbox(dyn, textvariable=h_var, from_=0.5, to=8, increment=0.5,
                           width=5, bg="#1a2430", fg=TEXT, relief="flat", justify="center",
                           insertbackground=TEXT, buttonbackground="#223140").pack(side="left", ipady=3)
            if kind == "地面贴图" and self.assets:
                cap("素材")
                a_idx = src.get("asset") if src and isinstance(src.get("asset"), int) and 0 <= src.get("asset") < len(self.assets) else 0
                asset_var = tk.StringVar(value=self.assets[a_idx]["name"])
                holders["asset"] = asset_var
                ttk.Combobox(dyn, textvariable=asset_var, width=12, state="readonly",
                             values=[a["name"] for a in self.assets]).pack(side="left", ipady=2)
            if kind == "建筑" and self.builds:
                cap("建筑")
                b_idx = src.get("build") if src and isinstance(src.get("build"), int) and 0 <= src.get("build") < len(self.builds) else 0
                build_var = tk.StringVar(value=self.builds[b_idx]["name"])
                holders["build"] = build_var
                ttk.Combobox(dyn, textvariable=build_var, width=12, state="readonly",
                             values=[b["name"] for b in self.builds]).pack(side="left", ipady=2)
            cap("颜色")
            color_var = tk.StringVar(value=src["color"] if src and src.get("color") else self.item_color)
            holders["color"] = color_var
            swatch = tk.Button(dyn, bg=color_var.get(), text="　", width=2, relief="flat",
                               cursor="hand2")

            def choose_color():
                from tkinter import colorchooser
                picked = colorchooser.askcolor(color=color_var.get(), parent=dlg, title="预设颜色")
                if picked and picked[1]:
                    color_var.set(picked[1])
                    swatch.configure(bg=picked[1])

            swatch.configure(command=choose_color)
            swatch.pack(side="left", ipady=2)

        kindbox.bind("<<ComboboxSelected>>", refresh)
        refresh()

        btns = tk.Frame(body, bg="#10161e")
        btns.pack(fill="x", pady=(12, 0))

        def confirm(_event=None):
            kind = kind_var.get()
            preset = {"name": name_var.get().strip() or f"预设 {len(self.presets) + 1}",
                      "kind": kind,
                      "color": holders["color"].get() if "color" in holders else self.item_color}
            if "n" in holders:
                try:
                    preset["n"] = max(1, min(16, int(float(holders["n"].get()))))
                except ValueError:
                    preset["n"] = 1
            if kind == "立方体":
                try:
                    preset["h"] = max(0.5, min(8.0, float(holders["h"].get())))
                except (ValueError, KeyError):
                    preset["h"] = 1.0
            if kind == "地面贴图" and "asset" in holders:
                for idx, asset in enumerate(self.assets):
                    if asset["name"] == holders["asset"].get():
                        preset["asset"] = idx
                        break
            if kind == "建筑" and "build" in holders:
                for idx, build in enumerate(self.builds):
                    if build["name"] == holders["build"].get():
                        preset["build"] = idx
                        break
            if edit_index is not None:
                self.presets[edit_index] = preset
                target = edit_index
                verb = "已更新预设"
            else:
                self.presets.append(preset)
                target = len(self.presets) - 1
                verb = "已保存预设"
            save_presets_file(self.presets)
            dlg.grab_release()
            dlg.destroy()
            self.activate_preset(target)
            self.status.set(f"{verb}「{preset['name']}」（{self.preset_title(preset)}）")

        tk.Button(btns, text="取消", command=dlg.destroy, bg="#1c2836", fg=TEXT,
                  activebackground="#2a3846", relief="flat", bd=0, cursor="hand2",
                  padx=18, pady=6, font=("Microsoft YaHei UI", 9)).pack(side="right")
        ok = tk.Button(btns, text="保存预设", command=confirm, bg=ACCENT, fg="#0d141b",
                       activebackground="#8fe2e4", relief="flat", bd=0, cursor="hand2",
                       padx=18, pady=6, font=("Microsoft YaHei UI", 9, "bold"))
        ok.pack(side="right", padx=(10, 0))

        dlg.bind("<Escape>", lambda _e: dlg.destroy())
        dlg.bind("<Return>", confirm)
        dlg.update_idletasks()
        dw, dh = dlg.winfo_reqwidth(), dlg.winfo_reqheight()
        dlg.geometry(f"+{self.winfo_rootx() + max(0, (self.winfo_width() - dw) // 2)}"
                     f"+{self.winfo_rooty() + max(0, (self.winfo_height() - dh) // 2)}")
        dlg.wait_visibility()
        dlg.grab_set()
        ok.focus_set()
        self.wait_window(dlg)

    def _draw_preset_preview(self, cv, kind):
        """弹窗顶部的 180×130 等距示意小图。"""
        cv.delete("all")
        cx, cy = 90, 70
        flat = lambda pts: sum(([q[0], q[1]] for q in pts), [])
        if kind == "平面":
            u = 18
            p = lambda a, b, z=0: (cx + (a - b) * u, cy + (a + b) * u * ISO_RATIO - z * u)
            n = 3
            base = "#4a929a"
            cv.create_polygon(*flat([p(0, 0), p(n, 0), p(n, n), p(0, n)]),
                              fill=shade(base, 1.12), outline=shade(base, 1.45), width=1.5)
            for i in range(1, n):
                cv.create_line(*p(i, 0), *p(i, n), fill="#0d141b", width=1)
                cv.create_line(*p(0, i), *p(n, i), fill="#0d141b", width=1)
            return
        if kind == "立方体":
            u = 30
            p = lambda a, b, z=0: (cx + (a - b) * u, cy + (a + b) * u * ISO_RATIO - z * u * 1.1)
            hg = 1.4
            base = "#5b9da6"
            cv.create_polygon(*flat([p(0, 1, 0), p(1, 1, 0), p(1, 1, hg), p(0, 1, hg)]),
                              fill=shade(base, .72), outline=shade(base, 1.15), width=1.5)
            cv.create_polygon(*flat([p(1, 0, 0), p(1, 1, 0), p(1, 1, hg), p(1, 0, hg)]),
                              fill=shade(base, .48), outline=shade(base, .95), width=1.5)
            cv.create_polygon(*flat([p(0, 0, hg), p(1, 0, hg), p(1, 1, hg), p(0, 1, hg)]),
                              fill=shade(base, 1.12), outline=shade(base, 1.45), width=1.5)
            return
        if kind == "树":
            u = 22
            bx = cx
            by = cy + u * ISO_RATIO
            cv.create_oval(bx-u*.65, by-u*.18, bx+u*.65, by+u*.22, fill="#142a27", outline="")
            cv.create_rectangle(bx-u*.10, by-u*.95, bx+u*.10, by, fill="#76543b", outline="#a57b52")
            cv.create_oval(bx-u*.72, by-u*2.05, bx+u*.72, by-u*.65, fill="#326b4c", outline="#70b77a", width=1.2)
            cv.create_oval(bx-u*.48, by-u*2.28, bx+u*.48, by-u*1.12, fill="#47885a", outline="#83c58b", width=1)
            return
        if kind == "建筑":
            u = 26
            p = lambda a, b, z=0: (cx + (a - b) * u, cy + (a + b) * u * ISO_RATIO - z * u * 1.1)
            wh, rg = 0.95, 1.8
            base = "#5b9da6"
            cv.create_polygon(*flat([p(-1, -1, wh), p(1, -1, wh), p(1, 0, rg), p(-1, 0, rg)]),
                              fill="#4a3a30", outline="#7d6450", width=1.2)  # 背坡屋面
            cv.create_polygon(*flat([p(-1, 1, wh), p(1, 1, wh), p(1, 1, 0), p(-1, 1, 0)]),
                              fill=shade(base, .72), outline="#bfe2e4", width=1.2)  # 左墙
            cv.create_polygon(*flat([p(1, -1, 0), p(1, 1, 0), p(1, 1, wh), p(1, -1, wh)]),
                              fill=shade(base, .48), outline="#bfe2e4", width=1.2)  # 右墙
            cv.create_polygon(*flat([p(-1, 1, wh), p(1, 1, wh), p(1, 0, rg), p(-1, 0, rg)]),
                              fill="#7a4a38", outline="#c98d6b", width=1.2)  # 前坡屋面
            cv.create_polygon(*flat([p(1, 1, wh), p(1, -1, wh), p(1, 0, rg)]),
                              fill="#8f5a45", outline="#d8a07e", width=1.2)  # 山墙
            return
        # 地面贴图：菱形 + 草点
        u = 24
        p = lambda a, b, z=0: (cx + (a - b) * u, cy + (a + b) * u * ISO_RATIO - z * u)
        cv.create_polygon(*flat([p(0, 0), p(2, 0), p(2, 2), p(0, 2)]),
                          fill="#22371f", outline="#5d9c4f", width=1.5)
        for a, b in ((.4, .5), (.9, .3), (1.2, .8), (.6, 1.1), (1.5, 1.2),
                     (1.0, 1.5), (1.4, .5), (.5, 1.6), (1.7, 1.6), (.8, .7)):
            gx, gy = p(a, b)
            cv.create_oval(gx-1.5, gy-1.5, gx+1.5, gy+1.5, fill="#69b46a", outline="")

    def pick_color(self):
        from tkinter import colorchooser
        chosen = colorchooser.askcolor(color=self.item_color, title="选择基色")
        if chosen and chosen[1]:
            self.item_color = chosen[1]
            self.color_btn.configure(bg=self.item_color, activebackground=self.item_color)
            self.status.set(f"当前基色：{self.item_color}")

    def _style(self):
        style = ttk.Style(self)
        style.theme_use("clam")
        style.configure("TCombobox", fieldbackground="#222d39", background="#222d39",
                        foreground=TEXT, arrowcolor=TEXT, bordercolor="#344352", padding=7)
        style.map("TCombobox", fieldbackground=[("readonly", "#222d39")],
                  foreground=[("readonly", TEXT)])

    def _build(self):
        header = tk.Frame(self, bg="#171e27", height=68, highlightthickness=1,
                          highlightbackground="#293542")
        header.pack(fill="x")
        header.pack_propagate(False)
        tk.Label(header, text="◇", fg=ACCENT, bg="#171e27", font=("Segoe UI", 24, "bold")).pack(side="left", padx=(22, 10))
        titlebox = tk.Frame(header, bg="#171e27")
        titlebox.pack(side="left", pady=12)
        tk.Label(titlebox, text="正交地图", fg=TEXT, bg="#171e27", font=("Microsoft YaHei UI", 15, "bold")).pack(anchor="w")
        tk.Label(titlebox, text="形体工坊  /  网格拼接预览", fg=MUTED, bg="#171e27", font=("Microsoft YaHei UI", 9)).pack(anchor="w")
        tk.Label(header, text="基础形体模式", fg="#b5c4d2", bg="#222d39", padx=12, pady=7,
                 font=("Microsoft YaHei UI", 9)).pack(side="right", padx=22)

        body = tk.Frame(self, bg=BG)
        body.pack(fill="both", expand=True, padx=20, pady=18)

        left = tk.Frame(body, bg=BG)
        left.pack(side="left", fill="both", expand=True)
        self.canvas = tk.Canvas(left, bg=CANVAS, highlightthickness=1, highlightbackground="#2b3946")
        self.canvas.pack(side="top", fill="both", expand=True)
        self._build_preview_overlay(left)

        presetbar = tk.Frame(left, bg=PANEL, highlightthickness=1, highlightbackground="#293542")
        presetbar.pack(side="bottom", fill="x", pady=(12, 0))
        tk.Label(presetbar, text="物体预设", fg=ACCENT, bg=PANEL,
                 font=("Microsoft YaHei UI", 10, "bold")).pack(side="left", padx=(16, 10))
        self.preset_chips = tk.Frame(presetbar, bg=PANEL)
        self.preset_chips.pack(side="left")
        self.render_preset_chips()
        # 建筑导入 + 卡片也放进下方栏：导入的建筑与预设并列可选
        tk.Frame(presetbar, bg="#293542", width=1).pack(side="left", fill="y", padx=(10, 8), pady=10)
        self._button(presetbar, "📥 导入建筑", self.import_build).pack(side="left", padx=(0, 8), pady=8)
        self.build_strip = tk.Frame(presetbar, bg=PANEL)
        self.build_strip.pack(side="left", padx=(0, 6), fill="y")
        # 尺寸/高度/颜色参数统一放在预设弹窗内调整；控件保留引用供放置逻辑读写，不再摆到下方栏
        self.sizebox = ttk.Combobox(presetbar, textvariable=self.size, width=9,
                                    values=["1 × 1", "2 × 2", "3 × 3"], state="readonly")
        self.color_btn = tk.Button(presetbar, text="■", bg=self.item_color, fg="white",
                                   activebackground=self.item_color, relief="flat", bd=0,
                                   cursor="hand2", padx=12, pady=5, command=self.pick_color)

        side_host = tk.Frame(body, bg=PANEL, width=250, highlightthickness=1, highlightbackground="#293542")
        side_host.pack(side="right", fill="y", padx=(16, 0))
        side_host.pack_propagate(False)
        # 侧栏内容较多时超出窗口高度：Canvas + 滚动条承载
        self.side_canvas = tk.Canvas(side_host, bg=PANEL, width=236, highlightthickness=0)
        side_scroll = tk.Scrollbar(side_host, orient="vertical", command=self.side_canvas.yview)
        self.side_canvas.configure(yscrollcommand=side_scroll.set)
        side_scroll.pack(side="right", fill="y")
        self.side_canvas.pack(side="left", fill="both", expand=True)
        side = tk.Frame(self.side_canvas, bg=PANEL)
        self.side_inner = side
        self.side_canvas.create_window((0, 0), window=side, anchor="nw", width=236)
        side.bind("<Configure>",
                  lambda _e: self.side_canvas.configure(scrollregion=self.side_canvas.bbox("all")))
        self._button(side, "＋  放置形体", self.activate_place, primary=True)
        util_row = tk.Frame(side, bg=PANEL)
        util_row.pack(fill="x", padx=16, pady=(0, 4))
        self._button(util_row, "↶ 撤销", self.undo, compact=True).pack(side="left", fill="x", expand=True, padx=(0, 4))
        self._button(util_row, "⌫ 清空", self.clear, compact=True).pack(side="left", fill="x", expand=True, padx=(0, 4))
        self._button(util_row, "⛶ 全屏", self.toggle_fullscreen, compact=True).pack(side="left", fill="x", expand=True)
        tk.Frame(side, bg="#303c49", height=1).pack(fill="x", padx=16, pady=12)
        self._label(side, "导出系统")
        self._button(side, "⬇  导出地图 JSON", self.export_json)
        self._button(side, "⬆  导入地图 JSON", self.import_json)
        self._button(side, "🖼  导出场景 PNG", self.export_png)
        tk.Frame(side, bg="#303c49", height=1).pack(fill="x", padx=16, pady=12)
        self._label(side, "正交网格校准 · 轴角公式")
        self._button(side, "测算轴角(参考点法)", self.measure_axes)
        axis_row = tk.Frame(side, bg=PANEL)
        axis_row.pack(fill="x", padx=16, pady=(0, 4))
        self._button(axis_row, "应用到画布网格", self.apply_axes, compact=True).pack(side="left", fill="x", expand=True, padx=(0, 4))
        self._button(axis_row, "重置标准等距", self.reset_axes, compact=True).pack(side="left", fill="x", expand=True)
        self._button(side, "▦ 方块模板 · 立方参考系", self.open_cube_tmpl)
        tk.Frame(side, bg="#303c49", height=1).pack(fill="x", padx=16, pady=12)
        self._label(side, "绿化贴图 · 俯视正方形 PNG")
        self.assetbox = ttk.Combobox(side, textvariable=self.asset_name, state="readonly")
        self.assetbox.pack(fill="x", padx=16, pady=(0, 8), ipady=2)
        self.assetbox.bind("<<ComboboxSelected>>", self.select_asset)
        self.strip_frame = tk.Frame(side, bg=PANEL)
        self.strip_frame.pack(fill="x", padx=16, pady=(0, 8))
        self._thumb_refs = []
        self._button(side, "导入并转换为等距贴图", self.import_png)
        self._button(side, "导出当前等距 PNG", self.export_png)
        tk.Frame(side, bg="#303c49", height=1).pack(fill="x", padx=16, pady=12)
        self._label(side, "素材校准 · 任意角度平面")
        calib_row = tk.Frame(side, bg=PANEL)
        calib_row.pack(fill="x", padx=16)
        tk.Label(calib_row, text="边长 N", fg="#c8d3de", bg=PANEL,
                 font=("Microsoft YaHei UI", 9)).pack(side="left", padx=(0, 6))
        tk.Spinbox(calib_row, textvariable=self.plane_n, from_=1, to=64, width=5,
                   bg="#222d39", fg=TEXT, relief="flat", justify="center").pack(side="left", ipady=2)
        self._button(calib_row, "校准平面模板", self.calibrate_plane, compact=True).pack(side="left", padx=(8, 0), fill="x", expand=True)
        tk.Frame(side, bg="#303c49", height=1).pack(fill="x", padx=16, pady=12)
        self._label(side, "建筑吸附网格 · 微调")
        build_fields = tk.Frame(side, bg=PANEL)
        build_fields.pack(fill="x", padx=16)
        self._build_spin(build_fields, "占地W", self.build_fw, 0, 0)
        self._build_spin(build_fields, "占地D", self.build_fd, 0, 2)
        self._build_spin(build_fields, "像素宽", self.build_fpw, 1, 0)
        self._build_spin(build_fields, "锚点X", self.build_ax, 1, 2)
        self._build_spin(build_fields, "锚点Y", self.build_ay, 2, 0)
        build_nav = tk.Frame(side, bg=PANEL)
        build_nav.pack(fill="x", padx=16, pady=(6, 0))
        for mark, dax, day in (("←", -1, 0), ("→", 1, 0), ("↑", 0, -1), ("↓", 0, 1)):
            self._button(build_nav, mark,
                         lambda da=dax, dy=day: self.nudge_build_anchor(da, dy),
                         compact=True).pack(side="left", fill="x", expand=True, padx=(0, 4))
        tk.Frame(side, bg="#303c49", height=1).pack(fill="x", padx=16, pady=12)
        tk.Label(side, text="视图", fg=TEXT, bg=PANEL, font=("Microsoft YaHei UI", 10, "bold")).pack(anchor="w", padx=18, pady=(0, 9))
        zoomrow = tk.Frame(side, bg=PANEL)
        zoomrow.pack(fill="x", padx=16)
        self._button(zoomrow, "−", lambda: self.zoom(.85), compact=True).pack(side="left", fill="x", expand=True)
        self.zoom_text = tk.Label(zoomrow, text="100%", fg=TEXT, bg=PANEL, width=7, font=("Segoe UI", 10))
        self.zoom_text.pack(side="left")
        self._button(zoomrow, "+", lambda: self.zoom(1.18), compact=True).pack(side="left", fill="x", expand=True)
        tk.Label(side, text="快捷键   Ctrl + Z 撤销", fg=MUTED, bg=PANEL, font=("Microsoft YaHei UI", 9)).pack(anchor="w", padx=18, pady=(17, 0))
        self._bind_side_wheel()

        footer = tk.Frame(self, bg="#171e27", height=34)
        footer.pack(fill="x", side="bottom")
        footer.pack_propagate(False)
        tk.Label(footer, textvariable=self.status, fg="#aab8c6", bg="#171e27", font=("Microsoft YaHei UI", 9)).pack(side="left", padx=20, pady=7)
        tk.Label(footer, text="等距网格  ·  1 格 = 48 px", fg=MUTED, bg="#171e27", font=("Microsoft YaHei UI", 9)).pack(side="right", padx=20)

    def _label(self, parent, text):
        row = tk.Frame(parent, bg=PANEL)
        row.pack(anchor="w", padx=18, pady=(14, 6), fill="x")
        tk.Frame(row, bg=ACCENT, width=3, height=14).pack(side="left", padx=(0, 7))
        tk.Label(row, text=text, fg="#c8d3de", bg=PANEL,
                 font=("Microsoft YaHei UI", 9, "bold")).pack(side="left")

    def _bind_side_wheel(self):
        """侧栏内所有子控件绑定滚轮：光标在侧栏上时滚动侧栏，画布缩放不受影响。"""
        def on_wheel(event):
            self.side_canvas.yview_scroll(-1 * (event.delta // 120), "units")

        stack = [self.side_inner]
        seen = set()
        while stack:
            w = stack.pop()
            if id(w) in seen:
                continue
            seen.add(id(w))
            try:
                w.bind("<MouseWheel>", on_wheel)
            except tk.TclError:
                pass
            stack.extend(w.winfo_children())

    def _button(self, parent, text, command, primary=False, compact=False):
        bg = "#2b7c85" if primary else "#222d39"
        fg = "#f3fbfc" if primary else TEXT
        b = tk.Button(parent, text=text, command=command, bg=bg, fg=fg, activebackground="#347d85",
                      activeforeground="white", relief="flat", bd=0, cursor="hand2",
                      font=("Microsoft YaHei UI", 9, "bold" if primary else "normal"),
                      padx=8 if compact else 12, pady=6 if compact else 9)
        if not compact:
            b.pack(fill="x", padx=16, pady=4)
        hover = "#34828c" if primary else "#2a3846"
        b.bind("<Enter>", lambda _e: b.configure(bg=hover))
        b.bind("<Leave>", lambda _e: b.configure(bg=bg))
        return b

    def update_sizes(self, _event=None):
        if self.mode.get() == "立方体":
            vals = ["1 × 1 × 1", "2 × 2 × 2", "3 × 3 × 3"]
        elif self.mode.get() == "平面":
            vals = ["1 × 1", "2 × 2", "3 × 3"]
        else:
            vals = ["1 × 1"]
        self.sizebox.configure(values=vals)
        self.size.set(vals[0])

    def origin(self):
        return (self.canvas.winfo_width() / 2 + self.pan[0],
                self.canvas.winfo_height() / 2 + 45 + self.pan[1])

    def axis_vectors(self):
        """世界 x/y 轴的屏幕方向向量：x 轴向右下，y 轴取负 x 分量即向左下。"""
        ax, ay = self.axis_x, self.axis_y
        ex = [math.cos(ax["ang"]) * ax["len"] * self.unit,
              math.sin(ax["ang"]) * ax["len"] * self.unit]
        ey = [-math.cos(ay["ang"]) * ay["len"] * self.unit,
              math.sin(ay["ang"]) * ay["len"] * self.unit]
        return ex, ey

    def project(self, x, y, z=0, ox=None, oy=None):
        if ox is None:
            ox, oy = self.origin()
        ex, ey = self.axis_vectors()
        return (ox + x*ex[0] + y*ey[0],
                oy + x*ex[1] + y*ey[1] - z*self.unit*self.z_scale)

    def screen_to_world(self, sx, sy):
        """屏幕坐标 → 连续网格坐标：解 [ex ey]·(gx,gy)=(px,py) 二元线性方程组（不取整）。"""
        ox, oy = self.origin()
        ex, ey = self.axis_vectors()
        det = ex[0]*ey[1] - ey[0]*ex[1]
        px, py = sx - ox, sy - oy
        return ((px*ey[1] - ey[0]*py) / det, (ex[0]*py - px*ex[1]) / det)

    def cell_from_event(self, event):
        wx, wy = self.screen_to_world(event.x, event.y)
        return round(wx), round(wy)

    def zoom(self, factor, event=None):
        """以光标（或画布中心）为锚点缩放，缩放前后锚点下的世界点不动。"""
        cx = self.canvas.winfo_width() / 2
        cy = self.canvas.winfo_height() / 2 + 45
        ax, ay = (event.x, event.y) if event else (cx, cy)
        wx, wy = self.screen_to_world(ax, ay)
        self.unit = max(20, min(120, self.unit*factor))
        ex, ey = self.axis_vectors()
        ox = ax - (wx*ex[0] + wy*ey[0])
        oy = ay - (wx*ex[1] + wy*ey[1])
        self.pan = [ox - cx, oy - cy]
        self.zoom_text.configure(text=f"{round(self.unit/42*100)}%")
        self.redraw()

    def wheel_zoom(self, event):
        self.zoom(1.15 if event.delta > 0 else 1/1.15, event)

    def redraw(self):
        if not hasattr(self, "canvas") or self.canvas.winfo_width() < 10:
            return
        c = self.canvas
        c.delete("all")
        w, h = c.winfo_width(), c.winfo_height()
        ox, oy = self.origin()
        extent = max(w, h) / self.unit + 4
        for i in range(-int(extent), int(extent)+1):
            a = self.project(i, -extent, ox=ox, oy=oy)
            b = self.project(i, extent, ox=ox, oy=oy)
            c.create_line(*a, *b, fill=GRID, width=1)
            a = self.project(-extent, i, ox=ox, oy=oy)
            b = self.project(extent, i, ox=ox, oy=oy)
            c.create_line(*a, *b, fill=GRID, width=1)
        c.create_text(18, 16, text="画布  /  正交网格", anchor="nw", fill="#9aabba", font=("Microsoft YaHei UI", 9))
        for item in depth_sort(self.items):
            self.draw_item(item)
        self.update_global_preview()

    # ---------- 功能 B：悬浮全局预览 ----------

    def _build_preview_overlay(self, parent):
        self.preview_collapsed = False
        self._preview_last = 0.0
        self.preview_zoom = 1.0
        self.preview_pan = [0.0, 0.0]
        self._preview_drag = None
        self._grip_drag = None
        self.preview_canvas = tk.Canvas(parent, width=160, height=110, bg="#0d141b",
                                        relief="flat", highlightthickness=1,
                                        highlightbackground="#2a3846")
        self.preview_toggle = tk.Canvas(parent, width=14, height=14, bg="#0d141b",
                                        highlightthickness=0, cursor="hand2")
        self.preview_round = tk.Canvas(parent, width=24, height=24, bg="#0d141b",
                                       highlightthickness=1, highlightbackground="#2a3846",
                                       cursor="hand2")
        # 右下角拖拽手柄：调整预览窗口大小
        self.preview_grip = tk.Canvas(parent, width=12, height=12, bg="#0d141b",
                                      highlightthickness=0, cursor="size_nw_se")
        self.preview_grip.create_line(3, 9, 9, 3, fill="#3d5063", width=2)
        self.preview_grip.create_line(7, 9, 9, 7, fill="#3d5063", width=2)
        self.preview_toggle.place(x=10, y=10)
        self.preview_canvas.place(x=10, y=28)
        self.preview_toggle.bind("<Button-1>", self.toggle_preview)
        self.preview_round.bind("<Button-1>", self.toggle_preview)
        # 预览视角：滚轮缩放、左键拖动平移、双击复位
        self.preview_canvas.bind("<MouseWheel>", self.preview_wheel)
        self.preview_canvas.bind("<Button-1>", self.preview_press)
        self.preview_canvas.bind("<B1-Motion>", self.preview_motion)
        self.preview_canvas.bind("<ButtonRelease-1>", self.preview_release)
        self.preview_canvas.bind("<Double-Button-1>", self.preview_reset_view)
        self.preview_grip.bind("<Button-1>", self.grip_press)
        self.preview_grip.bind("<B1-Motion>", self.grip_motion)
        self.preview_grip.bind("<ButtonRelease-1>", self.preview_release)
        self._place_preview_grip()
        self._draw_preview_chrome()

    def _place_preview_grip(self):
        if self.preview_collapsed:
            self.preview_grip.place_forget()
            return
        w = int(self.preview_canvas.cget("width"))
        h = int(self.preview_canvas.cget("height"))
        self.preview_grip.place(x=10 + w - 10, y=28 + h - 10)

    def preview_wheel(self, event):
        factor = 1.15 if event.delta > 0 else 1 / 1.15
        self.preview_zoom = max(0.4, min(8.0, self.preview_zoom * factor))
        self.update_global_preview(force=True)

    def preview_press(self, event):
        self._preview_drag = [event.x, event.y, self.preview_pan[0], self.preview_pan[1]]

    def preview_motion(self, event):
        if self._preview_drag:
            self.preview_pan[0] = self._preview_drag[2] + event.x - self._preview_drag[0]
            self.preview_pan[1] = self._preview_drag[3] + event.y - self._preview_drag[1]
            self.update_global_preview(force=True)

    def preview_release(self, _event=None):
        self._preview_drag = None
        self._grip_drag = None

    def preview_reset_view(self, _event=None):
        self.preview_zoom = 1.0
        self.preview_pan = [0.0, 0.0]
        self.update_global_preview(force=True)

    def grip_press(self, event):
        self._grip_drag = [event.x_root, event.y_root,
                           int(self.preview_canvas.cget("width")),
                           int(self.preview_canvas.cget("height"))]

    def grip_motion(self, event):
        if not self._grip_drag:
            return
        w = max(120, min(520, self._grip_drag[2] + event.x_root - self._grip_drag[0]))
        h = max(90, min(400, self._grip_drag[3] + event.y_root - self._grip_drag[1]))
        self.preview_canvas.configure(width=w, height=h)
        self._place_preview_grip()
        self.update_global_preview(force=True)

    def _draw_preview_chrome(self):
        t = self.preview_toggle
        t.delete("all")
        t.create_rectangle(1, 1, 13, 13, fill="#1b2733", outline="#2a3846")
        t.create_line(4, 7, 10, 7, fill="#9fd9db", width=2)
        r = self.preview_round
        r.delete("all")
        r.create_oval(2, 2, 22, 22, fill="#1b2733", outline="#63d2d6")
        r.create_oval(9, 9, 15, 15, fill="#63d2d6", outline="")

    def toggle_preview(self, _event=None):
        self.preview_collapsed = not self.preview_collapsed
        if self.preview_collapsed:
            self.preview_canvas.place_forget()
            self.preview_toggle.place_forget()
            self.preview_round.place(x=10, y=10)
        else:
            self.preview_round.place_forget()
            self.preview_toggle.place(x=10, y=10)
            self.preview_canvas.place(x=10, y=28)
            self.update_global_preview(force=True)
        self._place_preview_grip()

    def update_global_preview(self, force=False):
        """拍平预览：网格坐标 x→右、y→下，占地矩形与实际搭建每一格一一对应；>400 对象时限频。"""
        if self.preview_collapsed:
            return
        items = self.items
        if len(items) > 400 and not force:
            now = time.monotonic()
            if now - self._preview_last < 0.25:
                return
            self._preview_last = now
        cv = self.preview_canvas
        cv.delete("all")
        foots = [item_bounds(item) for item in items]
        cvw = int(cv.cget("width"))
        cvh = int(cv.cget("height"))
        if not foots:
            cv.create_text(cvw / 2, cvh / 2, text="（空场景）", fill=MUTED, font=("Microsoft YaHei UI", 9))
            return
        min_x = min(f[0] for f in foots)
        min_y = min(f[1] for f in foots)
        max_x = max(f[0] + f[2] for f in foots)
        max_y = max(f[1] + f[3] for f in foots)
        gw = max(max_x - min_x, 1)
        gh = max(max_y - min_y, 1)
        pad = 10
        cell = min((cvw - 2 * pad) / gw, (cvh - 2 * pad) / gh)
        ox = (cvw - gw * cell) / 2
        oy = (cvh - gh * cell) / 2
        # 视角缩放与平移：以窗口中心为缩放锚点
        z = self.preview_zoom
        cx, cy = cvw / 2, cvh / 2
        px, py = self.preview_pan

        def tp(x, y):
            return (cx + (x - cx) * z + px, cy + (y - cy) * z + py)

        kind_colors = {"平面": "#4a929a", "立方体": "#5b9da6", "树": "#3f8f5f",
                       "贴图": "#2f4a35", "建筑": "#5b9da6"}
        for item, (x, y, w, d) in zip(items, foots):
            color = item.get("color") or kind_colors.get(item["kind"], "#5b9da6")
            x0, y0 = tp(ox + (x - min_x) * cell, oy + (y - min_y) * cell)
            x1, y1 = tp(ox + (x - min_x + w) * cell, oy + (y - min_y + d) * cell)
            cv.create_rectangle(x0, y0, x1, y1,
                                fill=color, outline=shade(color, 0.55), width=1)

    def draw_item(self, item):
        kind = item["kind"]
        if kind == "树":
            self.draw_tree(item)
            return
        if kind == "贴图":
            self.draw_ground_image(item)
            return
        if kind == "建筑":
            self._draw_build(item)
            return

        x, y, n = item["x"], item["y"], item["n"]
        cube = kind == "立方体"
        base_color = item.get("color") or ("#5b9da6" if cube else "#4a929a")
        h = item.get("h", n) if cube else 0
        p = lambda a, b, z=0: self.project(a, b, z)
        c = self.canvas
        top = [p(x,y,h), p(x+n,y,h), p(x+n,y+n,h), p(x,y+n,h)]
        if cube and h > 0:
            left = [p(x,y+n,0), p(x+n,y+n,0), p(x+n,y+n,h), p(x,y+n,h)]
            right = [p(x+n,y,0), p(x+n,y+n,0), p(x+n,y+n,h), p(x+n,y,h)]
            c.create_polygon(*sum(([q[0],q[1]] for q in left), []),
                             fill=shade(base_color, .72), outline=shade(base_color, 1.15), width=1.5)
            c.create_polygon(*sum(([q[0],q[1]] for q in right), []),
                             fill=shade(base_color, .48), outline=shade(base_color, .95), width=1.5)
            c.create_polygon(*sum(([q[0],q[1]] for q in top), []),
                             fill=shade(base_color, 1.12), outline=shade(base_color, 1.45), width=1.5)
        else:
            c.create_polygon(*sum(([q[0],q[1]] for q in top), []),
                             fill=shade(base_color, 1.12), outline=shade(base_color, 1.45), width=1.5)
        if n > 1:
            for j in range(1, n):
                a, b = p(x+j, y, h), p(x+j, y+n, h)
                c.create_line(*a, *b, fill="#ffffff", stipple="gray25")
                a, b = p(x, y+j, h), p(x+n, y+j, h)
                c.create_line(*a, *b, fill="#ffffff", stipple="gray25")

    def draw_tree(self, item):
        u = self.unit
        cx, base = self.project(item["x"] + 0.5, item["y"] + 0.5)
        c = self.canvas
        c.create_oval(cx-u*.65, base-u*.18, cx+u*.65, base+u*.22,
                      fill="#142a27", outline="")
        c.create_rectangle(cx-u*.10, base-u*.95, cx+u*.10, base,
                           fill="#76543b", outline="#a57b52")
        c.create_oval(cx-u*.72, base-u*2.05, cx+u*.72, base-u*.65,
                      fill="#326b4c", outline="#70b77a", width=1.5)
        c.create_oval(cx-u*.48, base-u*2.28, cx+u*.48, base-u*1.12,
                      fill="#47885a", outline="#83c58b", width=1.2)

    def draw_ground_image(self, item):
        asset = self.assets[item["asset"]]
        n = item.get("n", 1)
        ex, ey = self.axis_vectors()
        px, py = self.project(item["x"], item["y"])
        width = max(2, round(n * (ex[0] - ey[0])))
        height = max(1, round(n * (ex[1] + ey[1])))
        key = (item["asset"], width, height)
        if key not in self.photo_cache:
            resized = asset["image"].resize((width, height), Image.Resampling.LANCZOS)
            self.photo_cache[key] = ImageTk.PhotoImage(resized)
        self.canvas.create_image(px + n * ey[0], py,
                                 image=self.photo_cache[key], anchor="nw")

    def _draw_build(self, item):
        if not 0 <= item["b"] < len(self.builds):
            return
        build = self.builds[item["b"]]
        ex, ey = self.axis_vectors()
        # 缩放按实际占地屏幕宽 fw·|ex|+fd·|ey|（校准/模板下不假设 2:1 对称）
        s = (build["fw"] * abs(ex[0]) + build["fd"] * abs(ey[0])) / build["fpw"]
        width = max(2, round(build["image"].width * s))
        height = max(1, round(build["image"].height * s))
        key = ("建筑", item["b"], width, height)
        if key not in self.build_photo:
            resized = build["image"].resize((width, height), Image.Resampling.LANCZOS)
            self.build_photo[key] = ImageTk.PhotoImage(resized)
        # 锚点 = 底面最下角：对应占地菱形的前下角 project(x+fw, y+fd)
        bx, by = self.project(item["x"] + build["fw"], item["y"] + build["fd"])
        self.canvas.create_image(bx - build["ax"] * s, by - build["ay"] * s,
                                 image=self.build_photo[key], anchor="nw")
        x, y, w, d = item["x"], item["y"], item["w"], item["d"]
        corners = [self.project(x, y), self.project(x + w, y),
                   self.project(x + w, y + d), self.project(x, y + d)]
        # 吸附网格轮廓：黄色高亮占地菱形（tkinter 无 alpha，用 stipple 近似半透明填充）
        self.canvas.create_polygon(*sum(([q[0], q[1]] for q in corners), []),
                                   fill="#ffcc40", stipple="gray25",
                                   outline="#ffcc40", dash=(4, 3))

    def import_png(self):
        path = filedialog.askopenfilename(
            title="选择俯视正方形 PNG",
            filetypes=[("PNG 图片", "*.png")],
        )
        if not path:
            return
        try:
            with Image.open(path) as source:
                ex, ey = self.axis_vectors()
                converted = square_to_iso(source, ex, ey)
        except (OSError, ValueError) as error:
            messagebox.showerror("无法转换素材", str(error))
            return

        name = os.path.splitext(os.path.basename(path))[0]
        self.assets.append({"name": name, "image": converted, "source": path})
        self.active_asset = len(self.assets) - 1
        self.assetbox.configure(values=[asset["name"] for asset in self.assets])
        self.asset_name.set(name)
        self.set_mode("地面贴图")
        self.update_asset_thumb()
        self.status.set(f"已转换 {name}：{converted.width} × {converted.height}，点击画布贴到网格")

    def select_asset(self, _event=None):
        index = self.assetbox.current()
        if index < 0:
            return
        self.active_asset = index
        self.set_mode("地面贴图")
        self.update_asset_thumb()
        self.status.set(f"当前贴图：{self.assets[index]['name']}，点击画布放置")

    # ---------- 素材缩略图 ----------

    def _thumb(self, pil_image, width=46, height=32):
        thumb = pil_image.copy()
        thumb.thumbnail((width, height), Image.Resampling.LANCZOS)
        return ImageTk.PhotoImage(thumb)

    def update_asset_thumb(self):
        self._thumb_refs.clear()
        for widget in self.strip_frame.winfo_children():
            widget.destroy()
        for index, asset in enumerate(self.assets):
            photo = self._thumb(asset["image"])
            self._thumb_refs.append(photo)
            label = tk.Label(self.strip_frame, image=photo, bg="#10151c",
                             cursor="hand2", padx=2, pady=2,
                             highlightthickness=1,
                             highlightbackground=ACCENT if index == self.active_asset else "#344352")
            label.pack(side="left", padx=(0, 5))
            label.bind("<Button-1>", lambda _e, i=index: self.select_strip_asset(i))

    def select_strip_asset(self, index):
        self.active_asset = index
        self.assetbox.configure(values=[a["name"] for a in self.assets])
        self.asset_name.set(self.assets[index]["name"])
        self.set_mode("地面贴图")
        self.update_asset_thumb()
        self.status.set(f"当前贴图：{self.assets[index]['name']}，点击画布放置")

    # ---------- 建筑吸附网格 ----------

    def _build_spin(self, parent, text, var, row, col):
        tk.Label(parent, text=text, fg="#c8d3de", bg=PANEL,
                 font=("Microsoft YaHei UI", 9)).grid(row=row, column=col, sticky="w", padx=(0, 5))
        spin = tk.Spinbox(parent, textvariable=var, from_=0, to=8192, width=6,
                          bg="#222d39", fg=TEXT, relief="flat", justify="center",
                          insertbackground=TEXT, command=self._on_build_edit)
        spin.grid(row=row, column=col + 1, sticky="w", pady=2, ipady=2)
        spin.bind("<Return>", self._on_build_edit)
        spin.bind("<FocusOut>", self._on_build_edit)
        spin.bind("<KeyRelease>", lambda _e: self._on_build_edit(write_back=False))
        return spin

    def import_build(self):
        paths = filedialog.askopenfilenames(
            title="选择建筑 PNG（可多选）",
            filetypes=[("PNG 图片", "*.png")],
        )
        if not paths:
            return
        loaded = 0
        for path in paths:
            filename = os.path.basename(path)
            try:
                with Image.open(path) as source:
                    image = source.convert("RGBA")
                self._add_build_image(os.path.splitext(filename)[0], image)
                loaded += 1
                build = self.builds[-1]
                if self.cube_axes:
                    fpw_desc = f"按方块模板轴自动换算 {round(build['fpw'])}px"
                else:
                    fpw_desc = f"按包围盒估算 {build['fpw']}px（导入方块模板后可自动精算）"
                self.status.set(f"已导入建筑 {build['name']}：锚点取底面最下角，占地像素宽{fpw_desc}")
            except (OSError, ValueError) as error:
                messagebox.showerror("无法导入建筑", f"{filename}：{error}")
        if loaded:
            self.update_build_ui()
            self.set_mode("建筑")

    def _add_build_image(self, name, image):
        """按 alpha 包围盒猜初始校准值并加入建筑列表：锚点＝底面最下角。"""
        # 有效像素阈值与网页版一致（alpha>16）：半透明外框/阴影不参与锚点与占地估算
        alpha = image.getchannel("A").point(lambda v: 255 if v > 16 else 0)
        bbox = alpha.getbbox()
        if bbox is None:
            raise ValueError("图中没有不透明像素")
        left, _top, right, bottom = bbox
        # 锚点＝底面最下角：最低有效像素行的中点（屋顶出界不影响占地），ay 取该行行号
        xs = [x for x in range(left, right) if alpha.getpixel((x, bottom - 1)) > 0]
        ax = (min(xs) + max(xs)) / 2
        if self.cube_axes:
            ca = self.cube_axes
            # 占地像素宽：有方块模板时按模板轴向量精确换算（默认占地 1×2）
            fpw = (ca["lenX"] * math.cos(math.radians(ca["angX"]))
                   + 2 * ca["lenY"] * math.cos(math.radians(ca["angY"])))
        else:
            fpw = max(1, right - left)
        self.builds.append({
            "name": name,
            "image": image,
            "fw": 1,
            "fd": 2,
            "fpw": max(1, fpw),
            "fph": max(1, round(fpw * ISO_RATIO)),
            "ax": ax,
            "ay": bottom - 1,
        })
        self.active_build = len(self.builds) - 1

    def update_build_ui(self):
        self._build_thumb_refs.clear()
        for widget in self.build_strip.winfo_children():
            widget.destroy()
        for index, build in enumerate(self.builds):
            photo = self._thumb(build["image"])
            self._build_thumb_refs.append(photo)
            label = tk.Label(self.build_strip, image=photo, bg="#10151c",
                             cursor="hand2", padx=2, pady=2,
                             highlightthickness=1,
                             highlightbackground=ACCENT if index == self.active_build else "#344352")
            label.pack(side="left", padx=(0, 5))
            label.bind("<Button-1>", lambda _e, i=index: self.select_build(i))
        if self.active_build is not None and self.active_build < len(self.builds):
            self._sync_build_vars(self.builds[self.active_build])
            self.update_build_status()

    def select_build(self, index):
        self.active_build = index
        self.update_build_ui()
        self.set_mode("建筑")

    def _sync_build_vars(self, build):
        self.build_fw.set(str(build["fw"]))
        self.build_fd.set(str(build["fd"]))
        self.build_fpw.set(str(round(build["fpw"])))
        self.build_ax.set(str(build["ax"]))
        self.build_ay.set(str(build["ay"]))

    def update_build_status(self):
        if self.active_build is None or self.active_build >= len(self.builds):
            return
        build = self.builds[self.active_build]
        ex, ey = self.axis_vectors()
        ground_w = build["fw"] * abs(ex[0]) + build["fd"] * abs(ey[0])
        s = ground_w / build["fpw"]
        self.status.set(
            f"建筑 {build['name']}：缩放 {s:.3f}×，显示 "
            f"{round(build['image'].width * s)} × {round(build['image'].height * s)} px，"
            f"占地屏幕宽 {round(ground_w)} px，"
            f"锚点 ({build['ax']}, {build['ay']})")

    def _on_build_edit(self, _event=None, write_back=True):
        if self.active_build is None or self.active_build >= len(self.builds):
            return
        build = self.builds[self.active_build]

        def read(var, fallback, low, high):
            try:
                return max(low, min(high, round(float(var.get()))))
            except ValueError:
                return fallback

        build["fw"] = read(self.build_fw, build["fw"], 1, 512)
        build["fd"] = read(self.build_fd, build["fd"], 1, 512)
        if self.cube_axes:
            # 有方块模板时占地像素宽按模板轴自动精算（同摄像机，比例可靠）
            ca = self.cube_axes
            build["fpw"] = (build["fw"] * ca["lenX"] * math.cos(math.radians(ca["angX"]))
                            + build["fd"] * ca["lenY"] * math.cos(math.radians(ca["angY"])))
            self.build_fpw.set(str(round(build["fpw"])))
        else:
            build["fpw"] = read(self.build_fpw, build["fpw"], 1, 8192)
        build["ax"] = read(self.build_ax, build["ax"], 0, 8192)
        build["ay"] = read(self.build_ay, build["ay"], 0, 8192)
        if write_back:
            self._sync_build_vars(build)
        self.update_build_status()
        self.redraw()

    def nudge_build_anchor(self, dax, day):
        if self.active_build is None or self.active_build >= len(self.builds):
            self.status.set("请先在建筑缩略图中选择一个建筑")
            return
        build = self.builds[self.active_build]
        build["ax"] += dax
        build["ay"] += day
        self._sync_build_vars(build)
        self.update_build_status()
        self.redraw()

    # ---------- 素材校准：检测四角 → 轴向角/压缩比 → 仿射矫正 ----------

    def _detect_quad(self, image):
        """行列极值取角：对任意旋转的凸四边形都成立。低分辨率扫描，角点按比例还原。"""
        scale = min(1.0, 1200 / max(image.size))
        small = image.convert("RGBA")
        if scale < 1.0:
            small = small.resize((max(1, round(image.width*scale)), max(1, round(image.height*scale))),
                                 Image.Resampling.BILINEAR)
        w, h = small.size
        px = small.load()
        rows, cols = {}, {}
        miny = maxy = minx = maxx = None
        for y in range(h):
            for x in range(w):
                if px[x, y][3] > 16:
                    if miny is None: miny = y
                    maxy = y
                    if minx is None or x < minx: minx = x
                    if maxx is None or x > maxx: maxx = x
                    r = rows.get(y)
                    rows[y] = (x, x) if r is None else (min(r[0], x), max(r[1], x))
                    c = cols.get(x)
                    cols[x] = (y, y) if c is None else (min(c[0], y), max(c[1], y))
        if miny is None:
            return None
        inv = 1 / scale
        t, b = rows[miny], rows[maxy]
        l, r = cols[minx], cols[maxx]
        return {
            "top": ((t[0]+t[1]) / 2 * inv, miny * inv),
            "bottom": ((b[0]+b[1]) / 2 * inv, maxy * inv),
            "left": (minx * inv, (l[0]+l[1]) / 2 * inv),
            "right": (maxx * inv, (r[0]+r[1]) / 2 * inv),
        }

    def calibrate_plane(self):
        path = filedialog.askopenfilename(title="选择平面模板 PNG", filetypes=[("PNG", "*.png")])
        if not path:
            return
        try:
            n = max(1, int(self.plane_n.get()))
        except ValueError:
            n = 10
        try:
            source = Image.open(path).convert("RGBA")
            quad = self._detect_quad(source)
            if quad is None:
                raise ValueError("图中没有不透明像素")
            top, right, left, bottom = quad["top"], quad["right"], quad["left"], quad["bottom"]
            ex = ((right[0]-top[0])/n, (right[1]-top[1])/n)
            ey = ((left[0]-top[0])/n, (left[1]-top[1])/n)
            len_x, len_y = math.hypot(*ex), math.hypot(*ey)
            dev = math.hypot(bottom[0]-(left[0]+right[0]-top[0]), bottom[1]-(left[1]+right[1]-top[1]))
            # 源→标准菱形仿射（三点对应，每格半宽 s=24）
            s = 24
            w_out, h_out = 2 * n * s, n * s
            q1, q2, q3 = (w_out/2, 0), (w_out/2 + n*s, n*s*0.5), (w_out/2 - n*s, n*s*0.5)
            dx1, dy1 = right[0]-top[0], right[1]-top[1]
            dx2, dy2 = left[0]-top[0], left[1]-top[1]
            dX1, dY1 = q2[0]-q1[0], q2[1]-q1[1]
            dX2, dY2 = q3[0]-q1[0], q3[1]-q1[1]
            det = dx1*dy2 - dx2*dy1
            if abs(det) < 1e-9:
                raise ValueError("四边形退化")
            a = (dX1*dy2 - dX2*dy1) / det
            c = (dx1*dX2 - dx2*dX1) / det
            b = (dY1*dy2 - dY2*dy1) / det
            d = (dx1*dY2 - dx2*dY1) / det
            e = q1[0] - a*top[0] - c*top[1]
            f = q1[1] - b*top[0] - d*top[1]
            # PIL AFFINE 数据是输出→输入的逆映射
            det_f = a*d - b*c
            coeffs = (d/det_f, -c/det_f, (c*f - d*e)/det_f,
                      -b/det_f, a/det_f, (b*e - a*f)/det_f)
            converted = source.transform((w_out, h_out), Image.AFFINE, coeffs,
                                         resample=Image.Resampling.BICUBIC)
            name = os.path.splitext(os.path.basename(path))[0] + "_校准"
            self.assets.append({"name": name, "image": converted, "source": path})
            self.active_asset = len(self.assets) - 1
            self.assetbox.configure(values=[asset["name"] for asset in self.assets])
            self.asset_name.set(name)
            self.set_mode("地面贴图")
            self.update_asset_thumb()
            self.status.set(
                f"校准 {name}：X 轴 {math.degrees(math.atan2(ex[1], ex[0])):.1f}° / {len_x:.1f}px每格，"
                f"Y 轴 {math.degrees(math.atan2(ey[1], ey[0])):.1f}° / {len_y:.1f}px每格，"
                f"压缩比 {len_x/len_y:.3f}，透视偏差 {dev:.1f}px，已生成 {w_out}×{h_out} 菱形")
        except (OSError, ValueError, KeyError) as error:
            messagebox.showerror("校准失败", str(error))

    # ---------- 正交网格校准（轴角公式）：参考点法测轴角 ----------

    def _axis_ref_points(self, image):
        """alpha 扫描四个参考点；大图先按 1200px 缩放扫描再按比例还原（同 _detect_quad 策略）。
        右/左竖边底 = 最右、最左列的最下方有效像素；底边右起/左起 = 最底行从右/左第一个有效像素。"""
        scale = min(1.0, 1200 / max(image.size))
        small = image.convert("RGBA")
        if scale < 1.0:
            small = small.resize((max(1, round(image.width*scale)), max(1, round(image.height*scale))),
                                 Image.Resampling.BILINEAR)
        w, h = small.size
        px = small.load()
        minx, maxx, maxy = w, -1, -1
        col_bottom = [-1] * w
        for y in range(h):
            for x in range(w):
                if px[x, y][3] > 16:
                    col_bottom[x] = y
                    if x < minx: minx = x
                    if x > maxx: maxx = x
                    if y > maxy: maxy = y
        if maxx < 0:
            return None
        bx_r = bx_l = -1
        for x in range(maxx, minx - 1, -1):
            if px[x, maxy][3] > 16:
                bx_r = x
                break
        for x in range(minx, maxx + 1):
            if px[x, maxy][3] > 16:
                bx_l = x
                break
        inv = 1 / scale
        fix = lambda p: (p[0] * inv, p[1] * inv)
        return {
            "right_edge_bottom": fix((maxx, col_bottom[maxx])),
            "left_edge_bottom": fix((minx, col_bottom[minx])),
            "bottom_right_first": fix((bx_r, maxy)),
            "bottom_left_first": fix((bx_l, maxy)),
        }

    def measure_axes(self, path=None):
        if path is None:
            path = filedialog.askopenfilename(title="选择平面 PNG（测算轴角）",
                                              filetypes=[("PNG 图片", "*.png")])
            if not path:
                return
        try:
            image = Image.open(path).convert("RGBA")
        except OSError as error:
            messagebox.showerror("无法读取图片", str(error))
            return
        pts = self._axis_ref_points(image)
        if pts is None:
            messagebox.showerror("测算失败", "图中没有不透明像素")
            return
        # 老板定义：X 轴 = 右竖边最低点 → 底边右起第一点（屏幕左下）；Y 轴 = 左竖边最低点 → 底边左起第一点
        vx = (pts["bottom_right_first"][0] - pts["right_edge_bottom"][0],
              pts["bottom_right_first"][1] - pts["right_edge_bottom"][1])
        vy = (pts["bottom_left_first"][0] - pts["left_edge_bottom"][0],
              pts["bottom_left_first"][1] - pts["left_edge_bottom"][1])
        ang_x = math.degrees(math.atan2(abs(vx[1]), abs(vx[0])))
        ang_y = math.degrees(math.atan2(abs(vy[1]), abs(vy[0])))
        # 单格实际长度 = (1 − 角度/90) × 48；正交投影下 z 不受影响，恒为 48
        len_x = (1 - ang_x / 90) * 48
        len_y = (1 - ang_y / 90) * 48
        self.last_axes = {"angX": ang_x, "angY": ang_y, "lenX": len_x, "lenY": len_y}
        self.status.set(
            f"参考点：右竖边底({pts['right_edge_bottom'][0]:.0f},{pts['right_edge_bottom'][1]:.0f})"
            f"→底边右起({pts['bottom_right_first'][0]:.0f},{pts['bottom_right_first'][1]:.0f})，"
            f"左竖边底({pts['left_edge_bottom'][0]:.0f},{pts['left_edge_bottom'][1]:.0f})"
            f"→底边左起({pts['bottom_left_first'][0]:.0f},{pts['bottom_left_first'][1]:.0f})；"
            f"X 轴 {ang_x:.1f}° / 单格 {len_x:.1f}px，Y 轴 {ang_y:.1f}° / 单格 {len_y:.1f}px，"
            f"z 恒 48px —— 点「应用到画布网格」生效")

    def apply_axes(self):
        if not self.last_axes:
            self.status.set("请先「测算轴角(参考点法)」再应用")
            return
        m = self.last_axes
        # 老板的 X 轴（屏幕左下）= 世界 +y；她的 Y 轴（屏幕右下）= 世界 +x
        self.axis_y = {"ang": math.radians(m["angX"]), "len": m["lenX"] / 42}
        self.axis_x = {"ang": math.radians(m["angY"]), "len": m["lenY"] / 42}
        self.z_scale = 48 / 42
        self.redraw()
        self.status.set(
            f"已应用：网格 X 轴 {m['angX']:.1f}° · Y 轴 {m['angY']:.1f}° · "
            f"单格 {m['lenX']:.1f}×{m['lenY']:.1f}px · 高 48px")

    def reset_axes(self):
        self.axis_x = {"ang": math.radians(30), "len": 32 / 42}
        self.axis_y = {"ang": math.radians(30), "len": 32 / 42}
        self.z_scale = Z_SCALE
        self.redraw()
        self.status.set("已重置为默认网格（轴角 30° · 单格 32px · 高 48px）")

    # ---------- 方块模板 · 立方参考系 ----------

    def open_cube_tmpl(self):
        dlg = tk.Toplevel(self)
        dlg.title("方块模板 · 立方参考系")
        dlg.configure(bg="#10161e")
        dlg.resizable(False, False)
        dlg.transient(self)

        body = tk.Frame(dlg, bg="#10161e")
        body.pack(fill="both", expand=True, padx=18, pady=14)
        tk.Label(body, text="导入与场景同摄像机渲染的方块 PNG（黑底/透明底），自动识别轮廓六顶点\n"
                            "直接量出三轴真实像素——不需要再算角度公式。重新导入即替换模板。",
                 fg=MUTED, bg="#10161e", font=("Microsoft YaHei UI", 9), justify="left").pack(anchor="w")

        preview = tk.Canvas(body, width=400, height=150, bg="#0b1117",
                            relief="flat", highlightthickness=1, highlightbackground="#2a3846")
        preview.pack(pady=(10, 4))
        info = tk.Label(body, text="尚未导入模板", fg="#c8d3de", bg="#10161e",
                        font=("Microsoft YaHei UI", 9), justify="left", anchor="w")
        info.pack(fill="x")

        row = tk.Frame(body, bg="#10161e")
        row.pack(fill="x", pady=(8, 2))
        x_var = tk.StringVar(value="")
        y_var = tk.StringVar(value="")
        z_var = tk.StringVar(value="")
        for label, var in (("X 边长", x_var), ("Y 边长", y_var), ("Z 高度", z_var)):
            tk.Label(row, text=label, fg="#c8d3de", bg="#10161e",
                     font=("Microsoft YaHei UI", 9)).pack(side="left", padx=(10, 4))
            tk.Entry(row, textvariable=var, width=7, bg="#1a2430", fg=TEXT, relief="flat",
                     justify="center", insertbackground=TEXT,
                     font=("Microsoft YaHei UI", 9)).pack(side="left")

        axes = {"angX": 30.0, "angY": 30.0}
        saved = load_cube_tmpl()
        if saved:
            axes.update(saved)
            x_var.set(f"{saved['lenX']:.1f}")
            y_var.set(f"{saved['lenY']:.1f}")
            z_var.set(f"{saved['zpx']:.1f}")
            info.configure(text=f"已载入上次模板数值：X {saved['lenX']:.1f}px @ {saved['angX']:.1f}°，"
                                f"Y {saved['lenY']:.1f}px @ {saved['angY']:.1f}°，Z {saved['zpx']:.1f}px"
                                f"（重新导入 PNG 可替换）")

        def import_image():
            path = filedialog.askopenfilename(title="选择方块渲染 PNG",
                                              filetypes=[("PNG", "*.png"), ("图片", "*.png;*.jpg;*.jpeg")])
            if not path:
                return
            try:
                img = Image.open(path).convert("RGBA")
                corners = detect_cube_corners(img)
                if not corners:
                    info.configure(text="模板里没有有效像素（黑底/透明底请保留原始渲染）")
                    return
                vx = (corners["UR"][0] - corners["T"][0], corners["UR"][1] - corners["T"][1])
                vy = (corners["UL"][0] - corners["T"][0], corners["UL"][1] - corners["T"][1])
                axes["angX"] = math.degrees(math.atan2(abs(vx[1]), abs(vx[0])))
                axes["angY"] = math.degrees(math.atan2(abs(vy[1]), abs(vy[0])))
                len_x = math.hypot(*vx)
                len_y = math.hypot(*vy)
                zpx = abs(corners["LR"][1] - corners["UR"][1])
                x_var.set(f"{len_x:.1f}")
                y_var.set(f"{len_y:.1f}")
                z_var.set(f"{zpx:.1f}")
                preview.delete("all")
                k = min(400 / img.width, 150 / img.height) * 0.9
                dw, dh = img.width * k, img.height * k
                dx, dy = (400 - dw) / 2, (150 - dh) / 2
                thumb = img.resize((max(1, round(dw)), max(1, round(dh))))
                self._cube_preview_ref = ImageTk.PhotoImage(thumb)
                preview.create_image(200, 75, image=self._cube_preview_ref)
                for key, color in (("T", "#ffd24a"), ("UR", "#ff8a4a"),
                                   ("UL", "#7ad0ff"), ("LR", "#ff5a5a")):
                    px, py = corners[key]
                    preview.create_oval(dx + px * k - 3, dy + py * k - 3,
                                        dx + px * k + 3, dy + py * k + 3,
                                        outline=color, width=2)
                info.configure(text=f"检测到方块轮廓：X 轴边 {len_x:.1f}px @ {axes['angX']:.1f}°，"
                                    f"Y 轴边 {len_y:.1f}px @ {axes['angY']:.1f}°，Z 高 {zpx:.1f}px\n"
                                    f"数值已填入输入框，可手动微调后应用")
                self.status.set(f"方块模板已识别：X {len_x:.1f} / Y {len_y:.1f} / Z {zpx:.1f} px")
            except (OSError, ValueError) as error:
                messagebox.showerror("导入失败", str(error))

        tk.Button(body, text="导入 / 替换方块 PNG", command=import_image, bg="#222d39", fg=TEXT,
                  activebackground="#2a3846", relief="flat", bd=0, cursor="hand2",
                  padx=14, pady=7, font=("Microsoft YaHei UI", 9)).pack(anchor="w", pady=(8, 2))

        btns = tk.Frame(body, bg="#10161e")
        btns.pack(fill="x", pady=(12, 0))

        def apply(_event=None):
            try:
                len_x = float(x_var.get())
                len_y = float(y_var.get())
                zpx = float(z_var.get())
            except ValueError:
                self.status.set("请先导入方块模板，或直接输入三轴像素数值")
                return
            if min(len_x, len_y, zpx) < 4:
                self.status.set("三轴数值太小（至少 4px）")
                return
            # 等比归一化：三轴比例严格保持，最大边缩到 64px 基准，适配画布缩放范围
            scale = 64 / max(len_x, len_y, zpx)
            self.axis_x = {"ang": math.radians(axes["angX"]), "len": len_x * scale / 42}
            self.axis_y = {"ang": math.radians(axes["angY"]), "len": len_y * scale / 42}
            self.z_scale = zpx * scale / 42
            self.cube_axes = {"angX": axes["angX"], "angY": axes["angY"],
                              "lenX": len_x, "lenY": len_y, "zpx": zpx}
            save_cube_tmpl(self.cube_axes)
            # 模板应用后：已导入建筑的占地像素宽全部按模板轴重算
            rad = math.radians
            for build in self.builds:
                build["fpw"] = (build["fw"] * len_x * math.cos(rad(axes["angX"]))
                                + build["fd"] * len_y * math.cos(rad(axes["angY"])))
            dlg.destroy()
            if self.builds:
                self.update_build_ui()
            self.redraw()
            self.status.set(f"已应用方块模板（比例 {len_x:.1f} : {len_y:.1f} : {zpx:.1f}，等比 ×{scale:.3f}）："
                            f"X {len_x * scale:.1f}px @ {axes['angX']:.1f}° · "
                            f"Y {len_y * scale:.1f}px @ {axes['angY']:.1f}° · Z {zpx * scale:.1f}px")

        tk.Button(btns, text="取消", command=dlg.destroy, bg="#1c2836", fg=TEXT,
                  activebackground="#2a3846", relief="flat", bd=0, cursor="hand2",
                  padx=18, pady=6, font=("Microsoft YaHei UI", 9)).pack(side="right")
        ok = tk.Button(btns, text="应用到网格", command=apply, bg=ACCENT, fg="#0d141b",
                       activebackground="#8fe2e4", relief="flat", bd=0, cursor="hand2",
                       padx=18, pady=6, font=("Microsoft YaHei UI", 9, "bold"))
        ok.pack(side="right", padx=(10, 0))

        dlg.bind("<Escape>", lambda _e: dlg.destroy())
        dlg.bind("<Return>", apply)
        dlg.update_idletasks()
        dw, dh = dlg.winfo_reqwidth(), dlg.winfo_reqheight()
        dlg.geometry(f"+{self.winfo_rootx() + max(0, (self.winfo_width() - dw) // 2)}"
                     f"+{self.winfo_rooty() + max(0, (self.winfo_height() - dh) // 2)}")
        dlg.wait_visibility()
        dlg.grab_set()
        ok.focus_set()
        self.wait_window(dlg)

    def export_png(self):
        if self.active_asset is None:
            messagebox.showinfo("没有可导出的贴图", "请先导入一个俯视正方形 PNG。")
            return
        asset = self.assets[self.active_asset]
        path = filedialog.asksaveasfilename(
            title="导出等距 PNG",
            defaultextension=".png",
            initialfile=f"{asset['name']}_iso.png",
            filetypes=[("PNG 图片", "*.png")],
        )
        if not path:
            return
        try:
            asset["image"].save(path, "PNG")
        except OSError as error:
            messagebox.showerror("导出失败", str(error))
            return
        self.status.set(f"已导出：{path}")

    def show_depth_demo(self):
        if self.items and not messagebox.askyesno("载入遮挡演示", "演示会替换当前画布，继续吗？"):
            return
        cells = [(0, y) for y in range(5)]
        cells += [(x, y) for y in (0, 2, 4) for x in (1, 2)]
        self.items = [
            {"x": x, "y": y, "n": 1, "kind": "立方体"}
            for x, y in reversed(cells)
        ]
        self.items.append({"x": 1, "y": 1, "n": 1, "kind": "树"})
        self.set_mode("树")
        self.status.set("树位于 E 字楼缺口：树冠压住远排，近排体块会遮住树根")
        self.redraw()

    def start_paint(self, event):
        self.painting = True
        self.painted = set()
        self.place_shape(event)

    def motion_paint(self, event):
        if not self.panning:
            self.place_shape(event)

    def end_paint(self, _event=None):
        self.painting = False
        self.painted = None

    def start_pan(self, event):
        self.panning = True
        self.pan_start = {"x": event.x, "y": event.y, "pan": list(self.pan)}
        self.canvas.configure(cursor="fleur")

    def motion_pan(self, event):
        if not self.panning:
            return
        self.pan = [self.pan_start["pan"][0] + event.x - self.pan_start["x"],
                    self.pan_start["pan"][1] + event.y - self.pan_start["y"]]
        self.redraw()

    def end_pan(self, _event=None):
        self.panning = False
        self.pan_start = None
        self.canvas.configure(cursor="")

    def delete_at(self, event):
        gx, gy = self.cell_from_event(event)
        for item in reversed(depth_sort(self.items)):
            x, y, w, d = item_bounds(item)
            if gx >= x and gx < x + w and gy >= y and gy < y + d:
                self.items.remove(item)
                self.status.set(f"已删除 {item['kind']} @ ({x}, {y})")
                self.redraw()
                return

    def place_shape(self, event):
        if not self.mode.get():
            self.status.set("请先在下方栏新建或选择预设（地面贴图 / 建筑也可先在右侧导入素材）")
            return
        mode = self.mode.get()
        if mode == "地面贴图" and self.active_asset is None:
            self.status.set("请先导入一个俯视正方形 PNG")
            return
        if mode == "建筑" and (self.active_build is None or self.active_build >= len(self.builds)):
            self.status.set("请先导入一个建筑 PNG")
            return
        gx, gy = self.cell_from_event(event)
        n = int(self.size.get().split("×")[0].strip())
        fw = fd = n
        if mode == "建筑":
            build = self.builds[self.active_build]
            fw, fd = build["fw"], build["fd"]
        covered = [f"{gx+dx},{gy+dy}" for dx in range(fw) for dy in range(fd)]
        if self.painted is not None and any(c in self.painted for c in covered):
            return
        item = {"x": gx, "y": gy, "n": n, "kind": mode, "color": self.item_color}
        if mode == "立方体":
            try:
                item["h"] = max(0.5, float(self.height.get()))
            except ValueError:
                item["h"] = 1.0
        if mode == "地面贴图":
            item["kind"] = "贴图"
            item["asset"] = self.active_asset
        if mode == "建筑":
            item = {"kind": "建筑", "x": gx, "y": gy, "n": 1,
                    "b": self.active_build, "w": fw, "d": fd}
        self.items.append(item)
        if self.painted is not None:
            self.painted.update(covered)
        self.status.set(f"已放置 {mode} · {self.size.get()} · 网格坐标 ({gx}, {gy})")
        self.redraw()

    def activate_place(self):
        if not self.mode.get():
            self.status.set("请先在下方栏新建或选择预设（地面贴图 / 建筑也可先在右侧导入素材）")
        else:
            self.status.set(f"点击画布放置：{self.mode.get()} · {self.size.get()}")
        self.canvas.focus_set()

    def undo(self):
        if self.items:
            self.items.pop()
            self.status.set("已撤销上一步")
            self.redraw()

    def clear(self):
        if self.items and messagebox.askyesno("清空画布", "要移除画布上的全部形体吗？"):
            self.items.clear()
            self.status.set("画布已清空")
            self.redraw()

    # ---------- 导出系统 ----------

    def _png_bytes(self, pil_image):
        buf = io.BytesIO()
        pil_image.save(buf, "PNG")
        return buf.getvalue()

    def _build_payload(self):
        return {
            "app": "正交地图·形体工坊",
            "version": 1,
            "grid": {"unit": self.unit, "ratio": ISO_RATIO},
            "assets": [
                {
                    "name": asset["name"],
                    "dataURL": "data:image/png;base64,"
                               + base64.b64encode(self._png_bytes(asset["image"])).decode(),
                }
                for asset in self.assets
            ],
            "builds": [
                {
                    "name": build["name"],
                    "dataURL": "data:image/png;base64,"
                               + base64.b64encode(self._png_bytes(build["image"])).decode(),
                    "fw": build["fw"], "fd": build["fd"],
                    "fpw": build["fpw"], "fph": build["fph"],
                    "ax": build["ax"], "ay": build["ay"],
                }
                for build in self.builds
            ],
            "items": self.items,
            "presets": self.presets,
        }

    def export_json(self):
        if not self.items and not self.assets and not self.builds:
            messagebox.showinfo("画布为空", "先放置一些内容再导出。")
            return
        payload = self._build_payload()
        path = filedialog.asksaveasfilename(
            title="导出地图 JSON", defaultextension=".json",
            initialfile="ortho-map.json", filetypes=[("JSON", "*.json")])
        if not path:
            return
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False)
        self.status.set(f"已导出地图 JSON：{len(self.items)} 个对象，{len(self.assets)} 个素材，"
                        f"{len(self.builds)} 个建筑")

    def _load_payload(self, data):
        if not isinstance(data.get("items"), list):
            raise ValueError("文件缺少 items 字段")
        self.assets = []
        for entry in data.get("assets", []):
            raw = base64.b64decode(entry["dataURL"].split(",", 1)[1])
            image = Image.open(io.BytesIO(raw)).convert("RGBA")
            self.assets.append({"name": entry.get("name", "asset"),
                                "image": image, "source": "imported"})
        self.photo_cache.clear()
        self.builds = []
        for entry in data.get("builds", []):
            raw = base64.b64decode(entry["dataURL"].split(",", 1)[1])
            image = Image.open(io.BytesIO(raw)).convert("RGBA")
            self.builds.append({
                "name": entry.get("name", "build"),
                "image": image,
                "fw": max(1, int(entry.get("fw", 1))),
                "fd": max(1, int(entry.get("fd", 2))),
                "fpw": max(1, int(entry.get("fpw", image.width))),
                "fph": max(1, int(entry.get("fph", round(image.width * ISO_RATIO)))),
                "ax": max(0, int(entry.get("ax", image.width // 2))),
                "ay": max(0, int(entry.get("ay", image.height - 1))),
            })
        self.build_photo.clear()
        self.items = data["items"]
        self.active_asset = 0 if self.assets else None
        self.active_build = 0 if self.builds else None
        self.assetbox.configure(values=[asset["name"] for asset in self.assets])
        if self.assets:
            self.asset_name.set(self.assets[0]["name"])
        self.update_build_ui()
        if isinstance(data.get("presets"), list):
            self.presets = data["presets"]
            self.active_preset = None
            save_presets_file(self.presets)
            self.render_preset_chips()

    def import_json(self):
        path = filedialog.askopenfilename(title="导入地图 JSON", filetypes=[("JSON", "*.json")])
        if not path:
            return
        try:
            with open(path, encoding="utf-8") as handle:
                data = json.load(handle)
            self._load_payload(data)
            self.status.set(f"已导入地图：{len(self.items)} 个对象，{len(self.assets)} 个素材，"
                            f"{len(self.builds)} 个建筑")
            self.redraw()
        except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError) as error:
            messagebox.showerror("导入失败", str(error))

    def _scene_bbox(self):
        """场景包围盒（虚拟原点 (0,0)、忽略平移，含立方体高度与树冠）。"""
        points = []
        for item in self.items:
            n = item.get("n", 1)
            if item["kind"] == "贴图":
                ex, ey = self.axis_vectors()
                px, py = self._pproj(item["x"], item["y"])
                points.append((px + n * ey[0], py))
                points.append((px + n * ex[0], py + n * (ex[1] + ey[1])))
                continue
            if item["kind"] == "建筑":
                if isinstance(item.get("b"), int) and 0 <= item["b"] < len(self.builds):
                    build = self.builds[item["b"]]
                    ex, ey = self.axis_vectors()
                    s = (build["fw"] * abs(ex[0]) + build["fd"] * abs(ey[0])) / build["fpw"]
                    bx, by = self._pproj(item["x"] + build["fw"], item["y"] + build["fd"])
                    points.append((bx - build["ax"] * s, by - build["ay"] * s))
                    points.append((bx + (build["image"].width - build["ax"]) * s,
                                   by + (build["image"].height - build["ay"]) * s))
                continue
            top = (item.get("h", n) if item["kind"] == "立方体"
                   else (2.3 if item["kind"] == "树" else 0))
            points.append(self.project(item["x"], item["y"], top, ox=0, oy=0))
            points.append(self.project(item["x"]+n, item["y"]+n, top, ox=0, oy=0))
            points.append(self.project(item["x"], item["y"]+n, ox=0, oy=0))
            points.append(self.project(item["x"]+n, item["y"], ox=0, oy=0))
        if not points:
            return None
        xs = [p[0] for p in points]
        ys = [p[1] for p in points]
        return min(xs), min(ys), max(xs), max(ys)

    def _pproj(self, x, y, z=0, dx=0.0, dy=0.0):
        ex, ey = self.axis_vectors()
        return (dx + x*ex[0] + y*ey[0],
                dy + x*ex[1] + y*ey[1] - z*self.unit*self.z_scale)

    def _render_item_pil(self, draw, canvas, item, dx, dy):
        kind = item["kind"]
        x, y, n = item["x"], item["y"], item.get("n", 1)
        if kind == "贴图":
            asset = self.assets[item["asset"]]
            ex, ey = self.axis_vectors()
            width = max(2, round(n * (ex[0] - ey[0])))
            height = max(1, round(n * (ex[1] + ey[1])))
            resized = asset["image"].resize((width, height), Image.Resampling.LANCZOS)
            px, py = self._pproj(x, y, dx=dx, dy=dy)
            canvas.paste(resized, (round(px + n * ey[0]), round(py)), resized)
            return
        if kind == "建筑":
            if isinstance(item.get("b"), int) and 0 <= item["b"] < len(self.builds):
                build = self.builds[item["b"]]
                ex, ey = self.axis_vectors()
                s = (build["fw"] * abs(ex[0]) + build["fd"] * abs(ey[0])) / build["fpw"]
                width = max(2, round(build["image"].width * s))
                height = max(1, round(build["image"].height * s))
                resized = build["image"].resize((width, height), Image.Resampling.LANCZOS)
                bx, by = self._pproj(x + build["fw"], y + build["fd"], dx=dx, dy=dy)
                canvas.paste(resized, (round(bx - build["ax"] * s), round(by - build["ay"] * s)), resized)
            return
        if kind == "树":
            u = self.unit
            cx, base = self._pproj(x + .5, y + .5, dx=dx, dy=dy)
            draw.ellipse([cx-u*.65, base-u*.18, cx+u*.65, base+u*.22], fill="#142a27")
            draw.rectangle([cx-u*.1, base-u*.95, cx+u*.1, base], fill="#76543b", outline="#a57b52")
            draw.ellipse([cx-u*.72, base-u*2.05, cx+u*.72, base-u*.65], fill="#326b4c", outline="#70b77a")
            draw.ellipse([cx-u*.48, base-u*2.28, cx+u*.48, base-u*1.12], fill="#47885a", outline="#83c58b")
            return
        cube = kind == "立方体"
        base = item.get("color") or ("#5b9da6" if cube else "#4a929a")
        h = item.get("h", n) if cube else 0
        top = [self._pproj(x, y, h, dx, dy),
               self._pproj(x+n, y, h, dx, dy),
               self._pproj(x+n, y+n, h, dx, dy),
               self._pproj(x, y+n, h, dx, dy)]
        if cube and h > 0:
            left = [self._pproj(x, y+n, 0, dx, dy), self._pproj(x+n, y+n, 0, dx, dy),
                    self._pproj(x+n, y+n, h, dx, dy), self._pproj(x, y+n, h, dx, dy)]
            right = [self._pproj(x+n, y, 0, dx, dy), self._pproj(x+n, y+n, 0, dx, dy),
                     self._pproj(x+n, y+n, h, dx, dy), self._pproj(x+n, y, h, dx, dy)]
            draw.polygon(left, fill=shade(base, .72), outline=shade(base, 1.15))
            draw.polygon(right, fill=shade(base, .48), outline=shade(base, .95))
            draw.polygon(top, fill=shade(base, 1.12), outline=shade(base, 1.45))
        else:
            draw.polygon(top, fill=shade(base, 1.12), outline=shade(base, 1.45))

    def export_png(self):
        bbox = self._scene_bbox()
        if bbox is None:
            messagebox.showinfo("画布为空", "先放置一些形体再导出。")
            return
        path = filedialog.asksaveasfilename(
            title="导出场景 PNG", defaultextension=".png",
            initialfile="ortho-scene.png", filetypes=[("PNG", "*.png")])
        if not path:
            return
        margin = 20
        min_x, min_y, max_x, max_y = bbox
        width = int(max_x - min_x) + margin * 2
        height = int(max_y - min_y) + margin * 2
        canvas = Image.new("RGBA", (max(2, width), max(2, height)), (0, 0, 0, 0))
        draw = ImageDraw.Draw(canvas)
        dx = margin - min_x
        dy = margin - min_y
        for item in depth_sort(self.items):
            self._render_item_pil(draw, canvas, item, dx, dy)
        canvas.save(path, "PNG")
        self.status.set(f"已导出场景 PNG（{canvas.width} × {canvas.height}，无网格）")


if __name__ == "__main__":
    IsoEditor().mainloop()
