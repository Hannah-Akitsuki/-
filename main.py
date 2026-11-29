import os
import tkinter as tk
from tkinter import ttk, messagebox, filedialog

from PIL import Image, ImageTk


BG = "#11161d"
PANEL = "#1a222c"
CANVAS = "#101820"
GRID = "#263542"
TEXT = "#e8eef5"
MUTED = "#9aaaba"
ACCENT = "#63d2d6"
ISO_RATIO = 0.5


def square_to_iso(source, ratio=ISO_RATIO):
    """把俯视正方形 RGBA 图片逆映射为等距菱形。"""
    if source.width != source.height:
        raise ValueError("俯视素材必须是正方形")
    size = source.width
    source = source.convert("RGBA")
    vertical = 1 / (2 * ratio)
    return source.transform(
        (size * 2, max(1, round(size * 2 * ratio))),
        Image.Transform.AFFINE,
        (0.5, vertical, -size / 2, -0.5, vertical, size / 2),
        resample=Image.Resampling.BICUBIC,
        fillcolor=(0, 0, 0, 0),
    )


def item_bounds(item):
    n = item.get("n", 1)
    return item["x"], item["y"], item.get("w", n), item.get("d", n)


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
        self.items = []
        self.assets = []
        self.active_asset = None
        self.photo_cache = {}
        self.mode = tk.StringVar(value="平面")
        self.size = tk.StringVar(value="1 × 1")
        self.asset_name = tk.StringVar()
        self.status = tk.StringVar(value="选择右侧形体，然后在画布上点击放置")
        self._style()
        self._build()
        self.canvas.bind("<Configure>", lambda _e: self.redraw())
        self.canvas.bind("<Button-1>", self.place_shape)
        self.bind("<Control-z>", lambda _e: self.undo())
        self.redraw()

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
        self.canvas = tk.Canvas(body, bg=CANVAS, highlightthickness=1, highlightbackground="#2b3946")
        self.canvas.pack(side="left", fill="both", expand=True)

        side = tk.Frame(body, bg=PANEL, width=250, highlightthickness=1, highlightbackground="#293542")
        side.pack(side="right", fill="y", padx=(16, 0))
        side.pack_propagate(False)
        tk.Label(side, text="形体工具", fg=TEXT, bg=PANEL, font=("Microsoft YaHei UI", 13, "bold")).pack(anchor="w", padx=18, pady=(20, 3))
        tk.Label(side, text="选择尺寸后，在画布点击放置", fg=MUTED, bg=PANEL, font=("Microsoft YaHei UI", 9)).pack(anchor="w", padx=18, pady=(0, 18))
        self._label(side, "形体类型")
        kind = ttk.Combobox(side, textvariable=self.mode,
                            values=["平面", "立方体", "树", "地面贴图"], state="readonly")
        kind.pack(fill="x", padx=16, pady=(0, 14), ipady=2)
        kind.bind("<<ComboboxSelected>>", self.update_sizes)
        self._label(side, "尺寸")
        self.sizebox = ttk.Combobox(side, textvariable=self.size, values=["1 × 1", "2 × 2", "3 × 3"], state="readonly")
        self.sizebox.pack(fill="x", padx=16, pady=(0, 16), ipady=2)

        self._button(side, "＋  放置形体", self.activate_place, primary=True)
        self._button(side, "↶  撤销上一步", self.undo)
        self._button(side, "⌫  清空画布", self.clear)
        tk.Frame(side, bg="#303c49", height=1).pack(fill="x", padx=16, pady=12)
        self._label(side, "绿化贴图 · 俯视正方形 PNG")
        self.assetbox = ttk.Combobox(side, textvariable=self.asset_name, state="readonly")
        self.assetbox.pack(fill="x", padx=16, pady=(0, 8), ipady=2)
        self.assetbox.bind("<<ComboboxSelected>>", self.select_asset)
        self._button(side, "导入并转换为等距贴图", self.import_png)
        self._button(side, "导出当前等距 PNG", self.export_png)
        self._button(side, "E 字楼 + 树遮挡演示", self.show_depth_demo)
        tk.Frame(side, bg="#303c49", height=1).pack(fill="x", padx=16, pady=12)
        tk.Label(side, text="视图", fg=TEXT, bg=PANEL, font=("Microsoft YaHei UI", 10, "bold")).pack(anchor="w", padx=18, pady=(0, 9))
        zoomrow = tk.Frame(side, bg=PANEL)
        zoomrow.pack(fill="x", padx=16)
        self._button(zoomrow, "−", lambda: self.zoom(.85), compact=True).pack(side="left", fill="x", expand=True)
        self.zoom_text = tk.Label(zoomrow, text="100%", fg=TEXT, bg=PANEL, width=7, font=("Segoe UI", 10))
        self.zoom_text.pack(side="left")
        self._button(zoomrow, "+", lambda: self.zoom(1.18), compact=True).pack(side="left", fill="x", expand=True)
        tk.Label(side, text="快捷键   Ctrl + Z 撤销", fg=MUTED, bg=PANEL, font=("Microsoft YaHei UI", 9)).pack(anchor="w", padx=18, pady=(17, 0))

        footer = tk.Frame(self, bg="#171e27", height=34)
        footer.pack(fill="x", side="bottom")
        footer.pack_propagate(False)
        tk.Label(footer, textvariable=self.status, fg="#aab8c6", bg="#171e27", font=("Microsoft YaHei UI", 9)).pack(side="left", padx=20, pady=7)
        tk.Label(footer, text="等距网格  ·  1 格 = 48 px", fg=MUTED, bg="#171e27", font=("Microsoft YaHei UI", 9)).pack(side="right", padx=20)

    def _label(self, parent, text):
        tk.Label(parent, text=text, fg="#c8d3de", bg=PANEL, font=("Microsoft YaHei UI", 9)).pack(anchor="w", padx=18, pady=(0, 6))

    def _button(self, parent, text, command, primary=False, compact=False):
        bg = "#286b73" if primary else "#222d39"
        fg = "#f3fbfc" if primary else TEXT
        b = tk.Button(parent, text=text, command=command, bg=bg, fg=fg, activebackground="#347d85",
                      activeforeground="white", relief="flat", bd=0, cursor="hand2",
                      font=("Microsoft YaHei UI", 9, "bold" if primary else "normal"),
                      padx=8 if compact else 12, pady=6 if compact else 9)
        if not compact:
            b.pack(fill="x", padx=16, pady=4)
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
        return self.canvas.winfo_width() / 2, self.canvas.winfo_height() / 2 + 45

    def project(self, x, y, z=0, ox=None, oy=None):
        if ox is None:
            ox, oy = self.origin()
        return ox + (x-y)*self.unit, oy + (x+y)*self.unit*.5 - z*self.unit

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

    def draw_item(self, item):
        kind = item["kind"]
        if kind == "树":
            self.draw_tree(item)
            return
        if kind == "贴图":
            self.draw_ground_image(item)
            return

        x, y, n = item["x"], item["y"], item["n"]
        cube = kind == "立方体"
        p = lambda a,b,z=0: self.project(a,b,z)
        c = self.canvas
        top = [p(x,y,n if cube else 0), p(x+n,y,n if cube else 0), p(x+n,y+n,n if cube else 0), p(x,y+n,n if cube else 0)]
        if cube:
            left = [p(x,y,0), p(x+n,y,0), p(x+n,y,n), p(x,y,n)]
            right = [p(x+n,y,0), p(x+n,y+n,0), p(x+n,y+n,n), p(x+n,y,n)]
            c.create_polygon(*sum(([q[0],q[1]] for q in left), []), fill="#315c68", outline="#57909a", width=1.5)
            c.create_polygon(*sum(([q[0],q[1]] for q in right), []), fill="#244652", outline="#4b7d87", width=1.5)
            c.create_polygon(*sum(([q[0],q[1]] for q in top), []), fill="#5b9da6", outline="#91dce0", width=1.5)
            if n > 1:
                for j in range(1,n):
                    a,b=p(x+j,y,n),p(x+j,y+n,n); c.create_line(*a,*b,fill="#b3e6e8",stipple="gray50")
                    a,b=p(x,y+j,n),p(x+n,y+j,n); c.create_line(*a,*b,fill="#b3e6e8",stipple="gray50")
        else:
            c.create_polygon(*sum(([q[0],q[1]] for q in top), []), fill="#4a929a", outline="#92dfe0", width=1.5)
            if n > 1:
                for j in range(1,n):
                    c.create_line(*p(x+j,y),*p(x+j,y+n),fill="#b3e6e8",stipple="gray50")
                    c.create_line(*p(x,y+j),*p(x+n,y+j),fill="#b3e6e8",stipple="gray50")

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
        width = max(2, round(2 * n * self.unit))
        height = max(1, round(2 * n * self.unit * ISO_RATIO))
        key = (item["asset"], width, height)
        if key not in self.photo_cache:
            resized = asset["image"].resize((width, height), Image.Resampling.LANCZOS)
            self.photo_cache[key] = ImageTk.PhotoImage(resized)
        top_x, top_y = self.project(item["x"], item["y"])
        self.canvas.create_image(top_x-n*self.unit, top_y,
                                 image=self.photo_cache[key], anchor="nw")

    def import_png(self):
        path = filedialog.askopenfilename(
            title="选择俯视正方形 PNG",
            filetypes=[("PNG 图片", "*.png")],
        )
        if not path:
            return
        try:
            with Image.open(path) as source:
                converted = square_to_iso(source)
        except (OSError, ValueError) as error:
            messagebox.showerror("无法转换素材", str(error))
            return

        name = os.path.splitext(os.path.basename(path))[0]
        self.assets.append({"name": name, "image": converted, "source": path})
        self.active_asset = len(self.assets) - 1
        self.assetbox.configure(values=[asset["name"] for asset in self.assets])
        self.asset_name.set(name)
        self.mode.set("地面贴图")
        self.update_sizes()
        self.status.set(f"已转换 {name}：{converted.width} × {converted.height}，点击画布贴到网格")

    def select_asset(self, _event=None):
        index = self.assetbox.current()
        if index < 0:
            return
        self.active_asset = index
        self.mode.set("地面贴图")
        self.update_sizes()
        self.status.set(f"当前贴图：{self.assets[index]['name']}，点击画布放置")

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
        self.mode.set("树")
        self.update_sizes()
        self.status.set("树位于 E 字楼缺口：树冠压住远排，近排体块会遮住树根")
        self.redraw()

    def place_shape(self, event):
        mode = self.mode.get()
        if mode == "地面贴图" and self.active_asset is None:
            self.status.set("请先导入一个俯视正方形 PNG")
            return
        ox, oy = self.origin()
        dx, dy = event.x-ox, (event.y-oy)*2
        gx, gy = (dx+dy)/(2*self.unit), (dy-dx)/(2*self.unit)
        gx, gy = round(gx), round(gy)
        n = int(self.size.get().split("×")[0].strip())
        item = {"x": gx, "y": gy, "n": n, "kind": mode}
        if mode == "地面贴图":
            item["kind"] = "贴图"
            item["asset"] = self.active_asset
        self.items.append(item)
        self.status.set(f"已放置 {mode} · {self.size.get()} · 网格坐标 ({gx}, {gy})")
        self.redraw()

    def activate_place(self):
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

    def zoom(self, factor):
        self.unit = max(20, min(76, self.unit*factor))
        self.zoom_text.configure(text=f"{round(self.unit/42*100)}%")
        self.redraw()


if __name__ == "__main__":
    IsoEditor().mainloop()
