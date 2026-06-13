"""
FTP 客户端图形界面 — 基于 tkinter 实现

布局结构：
┌──────────────────────────────────────────────────┐
│  主机:[____] 端口:[21] 用户:[____] 密码:[____]     │
│  [连接] [断开]  [历史▾]      ● 状态信息            │
├─────────────────────┬────────────────────────────┤
│  本地文件 (Local)    │  远程文件 (Remote)          │
│  [路径栏] [↑] [↻]   │  [路径栏] [↑] [↻] [新建📁] │
│  ┌───────────────┐  │  ┌──────────────────────┐  │
│  │ Name/Size/Type│  │  │ Name/Size/Date/Perms │  │
│  │ 树形列表       │  │  │ 树形列表              │  │
│  └───────────────┘  │  └──────────────────────┘  │
├─────────────────────┴────────────────────────────┤
│  传输队列                                    [清空]│
│  ┌────────────────────────────────────────────┐  │
│  │ ↓ file.zip  ████████░░ 80%  2.3MB/s  [✕]  │  │
│  └────────────────────────────────────────────┘  │
├──────────────────────────────────────────────────┤
│  FTP 日志                                        │
│  ┌────────────────────────────────────────────┐  │
│  │ >> USER anonymous                         │  │
│  │ << 230 Login successful                   │  │
│  └────────────────────────────────────────────┘  │
└──────────────────────────────────────────────────┘
"""

import tkinter as tk
from tkinter import ttk, messagebox, simpledialog, filedialog
import os
import sys
import threading
import queue
import time
import datetime
from pathlib import Path

from ftp_core import FTPClient, FTPError
from database import Database


# ==================== 工具函数 ====================

def format_size(size: int) -> str:
    """将字节数格式化为人类可读的字符串"""
    if size < 1024:
        return f"{size} B"
    elif size < 1024 * 1024:
        return f"{size / 1024:.1f} KB"
    elif size < 1024 * 1024 * 1024:
        return f"{size / (1024 * 1024):.1f} MB"
    else:
        return f"{size / (1024 * 1024 * 1024):.2f} GB"


def format_speed(bytes_per_sec: float) -> str:
    """格式化传输速度"""
    if bytes_per_sec < 1024:
        return f"{bytes_per_sec:.0f} B/s"
    elif bytes_per_sec < 1024 * 1024:
        return f"{bytes_per_sec / 1024:.1f} KB/s"
    else:
        return f"{bytes_per_sec / (1024 * 1024):.2f} MB/s"


def get_file_type(name: str, is_dir: bool) -> str:
    """根据文件名和类型返回文件类型描述"""
    if is_dir:
        return "文件夹"
    ext = os.path.splitext(name)[1].lower()
    type_map = {
        '.txt': '文本文件', '.py': 'Python 文件', '.c': 'C 源文件',
        '.cpp': 'C++ 源文件', '.h': '头文件', '.java': 'Java 源文件',
        '.js': 'JavaScript', '.html': 'HTML', '.css': 'CSS',
        '.json': 'JSON', '.xml': 'XML', '.md': 'Markdown',
        '.zip': '压缩包', '.rar': '压缩包', '.7z': '压缩包',
        '.tar': '压缩包', '.gz': '压缩包',
        '.jpg': '图片', '.jpeg': '图片', '.png': '图片', '.gif': '图片',
        '.pdf': 'PDF 文档', '.doc': 'Word 文档', '.docx': 'Word 文档',
        '.xls': 'Excel', '.xlsx': 'Excel',
        '.mp3': '音频', '.mp4': '视频', '.avi': '视频',
        '.exe': '可执行文件', '.dll': '动态库', '.so': '动态库',
    }
    return type_map.get(ext, f'{ext.upper()} 文件' if ext else '文件')


def get_windows_drives() -> list[str]:
    """获取 Windows 系统的盘符列表"""
    drives = []
    for letter in 'ABCDEFGHIJKLMNOPQRSTUVWXYZ':
        drive = f'{letter}:\\'
        if os.path.exists(drive):
            drives.append(drive)
    return drives


# ==================== 本地文件浏览器 ====================

class LocalBrowser(ttk.Frame):
    """本地文件系统浏览器"""

    def __init__(self, parent, app, **kwargs):
        super().__init__(parent, **kwargs)
        self._app = app          # 主应用引用
        self._current_dir = os.path.expanduser('~')
        self._history = []       # 导航历史

        self._build_ui()
        self._refresh()

    def _build_ui(self):
        # ---- 工具栏 ----
        toolbar = ttk.Frame(self)
        toolbar.pack(fill=tk.X, padx=2, pady=2)

        ttk.Button(toolbar, text='↑', width=3, command=self._go_up).pack(side=tk.LEFT, padx=1)
        ttk.Button(toolbar, text='↻', width=3, command=self._refresh).pack(side=tk.LEFT, padx=1)

        self._path_var = tk.StringVar()
        path_entry = ttk.Entry(toolbar, textvariable=self._path_var)
        path_entry.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(4, 0))
        path_entry.bind('<Return>', lambda e: self._navigate_to(self._path_var.get()))

        # ---- 文件列表 ----
        columns = ('name', 'size', 'type', 'modified')
        self._tree = ttk.Treeview(self, columns=columns, show='headings',
                                  selectmode='extended')
        self._tree.heading('name', text='名称', command=lambda: self._sort_by('name'))
        self._tree.heading('size', text='大小', command=lambda: self._sort_by('size'))
        self._tree.heading('type', text='类型', command=lambda: self._sort_by('type'))
        self._tree.heading('modified', text='修改日期')

        self._tree.column('name', width=260, minwidth=100)
        self._tree.column('size', width=90, minwidth=60, anchor=tk.E)
        self._tree.column('type', width=100, minwidth=60)
        self._tree.column('modified', width=140, minwidth=80)

        # 滚动条 + 文件列表（用 pack 布局，放在一个 frame 中）
        list_frame = ttk.Frame(self)
        list_frame.pack(fill=tk.BOTH, expand=True)

        vsb = ttk.Scrollbar(list_frame, orient=tk.VERTICAL, command=self._tree.yview)
        self._tree.configure(yscrollcommand=vsb.set)
        self._tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        vsb.pack(side=tk.RIGHT, fill=tk.Y)

        # 绑定事件
        self._tree.bind('<Double-1>', self._on_double_click)
        self._tree.bind('<Button-3>', self._on_right_click)   # 保留以备后用

    def _refresh(self):
        """刷新当前目录的文件列表"""
        self._tree.delete(*self._tree.get_children())
        self._path_var.set(self._current_dir)

        try:
            entries = []
            # 如果在根目录（盘符列表）
            if self._current_dir == '/':
                for drive in get_windows_drives():
                    entries.append({
                        'name': drive.rstrip('\\'),
                        'size': 0,
                        'type': '磁盘',
                        'modified': '',
                        'is_dir': True,
                        'path': drive
                    })
            else:
                with os.scandir(self._current_dir) as it:
                    for entry in it:
                        try:
                            stat = entry.stat()
                            entries.append({
                                'name': entry.name,
                                'size': stat.st_size if not entry.is_dir() else 0,
                                'type': get_file_type(entry.name, entry.is_dir()),
                                'modified': datetime.datetime.fromtimestamp(
                                    stat.st_mtime).strftime('%Y-%m-%d %H:%M'),
                                'is_dir': entry.is_dir(),
                                'path': entry.path
                            })
                        except OSError:
                            pass

            # 排序：文件夹在前，然后按名称排序
            dirs = [e for e in entries if e['is_dir']]
            files = [e for e in entries if not e['is_dir']]
            dirs.sort(key=lambda x: x['name'].lower())
            files.sort(key=lambda x: x['name'].lower())

            for e in dirs + files:
                icon = '📁 ' if e['is_dir'] else '📄 '
                size_str = '' if e['is_dir'] else format_size(e['size'])
                self._tree.insert('', tk.END, values=(
                    icon + e['name'], size_str, e['type'], e['modified']
                ), tags=('dir' if e['is_dir'] else 'file',))

            # 设置标签颜色
            self._tree.tag_configure('dir', foreground='#0066CC')
            self._tree.tag_configure('file', foreground='#333333')

        except PermissionError:
            messagebox.showwarning('权限不足', f'无法访问目录:\n{self._current_dir}')
        except Exception as e:
            messagebox.showerror('错误', f'读取目录失败:\n{e}')

        self._update_status()

    def _get_selected_items(self) -> list[dict]:
        """获取当前选中的文件/目录信息"""
        selected = []
        for item_id in self._tree.selection():
            values = self._tree.item(item_id, 'values')
            tags = self._tree.item(item_id, 'tags')
            if values:
                raw_name = values[0]
                # 移除图标前缀
                name = raw_name[2:] if raw_name.startswith(('📁 ', '📄 ')) else raw_name
                selected.append({
                    'name': name,
                    'is_dir': 'dir' in tags,
                    'path': os.path.join(self._current_dir, name)
                })
        return selected

    def _on_double_click(self, event):
        """双击处理：文件夹则进入，文件则上传"""
        items = self._get_selected_items()
        if not items:
            return
        item = items[0]
        if item['is_dir']:
            self._navigate_to(item['path'])
        else:
            # 上传文件
            if self._app.ftp.connected:
                self._app.start_upload(item['path'], os.path.basename(item['path']))
            else:
                messagebox.showinfo('提示', '请先连接到 FTP 服务器')

    def _on_right_click(self, event):
        """右键菜单"""
        items = self._get_selected_items()
        menu = tk.Menu(self, tearoff=0)
        if items:
            menu.add_command(label='上传', command=lambda: self._upload_items(items))
        menu.add_command(label='刷新', command=self._refresh)
        menu.add_separator()
        menu.add_command(label='新建文件夹...', command=self._new_folder)
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    def _upload_items(self, items):
        if not self._app.ftp.connected:
            messagebox.showinfo('提示', '请先连接到 FTP 服务器')
            return
        for item in items:
            if not item['is_dir']:
                self._app.start_upload(item['path'], item['name'])

    def _navigate_to(self, path: str):
        """导航到指定目录"""
        path = os.path.abspath(path)
        if os.path.isdir(path):
            self._history.append(self._current_dir)
            self._current_dir = path
            self._refresh()

    def _go_up(self):
        """返回上级目录"""
        parent = os.path.dirname(self._current_dir)
        if parent != self._current_dir:
            self._navigate_to(parent)
        elif sys.platform == 'win32':
            # 在盘符根目录，显示所有盘符
            self._current_dir = '/'
            self._refresh()

    def _go_to_drive(self, drive: str):
        """跳转到指定盘符"""
        self._navigate_to(drive)

    def _new_folder(self):
        """在当前目录下新建文件夹"""
        name = simpledialog.askstring('新建文件夹', '请输入文件夹名称:', parent=self)
        if name:
            try:
                os.mkdir(os.path.join(self._current_dir, name))
                self._refresh()
            except Exception as e:
                messagebox.showerror('错误', f'创建文件夹失败:\n{e}')

    def _update_status(self):
        """更新状态栏中本地文件信息"""
        count = len(self._tree.get_children())
        self._app.set_status_left(f'本地: {count} 个项目')

    def _sort_by(self, col: str):
        """点击列标题排序（简单实现，仅重新刷新）"""
        self._refresh()  # 当前实现已自动排序

    def get_current_dir(self) -> str:
        return self._current_dir


# ==================== 远程文件浏览器 ====================

class RemoteBrowser(ttk.Frame):
    """远程 FTP 文件浏览器"""

    def __init__(self, parent, app, **kwargs):
        super().__init__(parent, **kwargs)
        self._app = app

        self._build_ui()

    def _build_ui(self):
        # ---- 工具栏 ----
        toolbar = ttk.Frame(self)
        toolbar.pack(fill=tk.X, padx=2, pady=2)

        ttk.Button(toolbar, text='↑', width=3, command=self._go_up).pack(side=tk.LEFT, padx=1)
        ttk.Button(toolbar, text='↻', width=3, command=self._refresh).pack(side=tk.LEFT, padx=1)
        ttk.Button(toolbar, text='📁+', width=3, command=self._new_folder).pack(side=tk.LEFT, padx=1)

        self._path_var = tk.StringVar(value='/')
        path_entry = ttk.Entry(toolbar, textvariable=self._path_var)
        path_entry.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(4, 0))
        path_entry.bind('<Return>', lambda e: self._navigate_to(self._path_var.get()))

        # ---- 文件列表 ----
        columns = ('name', 'size', 'date', 'perms')
        self._tree = ttk.Treeview(self, columns=columns, show='headings',
                                  selectmode='extended')
        self._tree.heading('name', text='名称')
        self._tree.heading('size', text='大小')
        self._tree.heading('date', text='修改日期')
        self._tree.heading('perms', text='权限')

        self._tree.column('name', width=260, minwidth=100)
        self._tree.column('size', width=90, minwidth=60, anchor=tk.E)
        self._tree.column('date', width=130, minwidth=80)
        self._tree.column('perms', width=90, minwidth=60)

        list_frame = ttk.Frame(self)
        list_frame.pack(fill=tk.BOTH, expand=True)

        vsb = ttk.Scrollbar(list_frame, orient=tk.VERTICAL, command=self._tree.yview)
        self._tree.configure(yscrollcommand=vsb.set)
        self._tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        vsb.pack(side=tk.RIGHT, fill=tk.Y)

        # 绑定事件
        self._tree.bind('<Double-1>', self._on_double_click)
        self._tree.bind('<Button-3>', self._on_right_click)

    def _refresh(self):
        """刷新远程目录列表"""
        self._tree.delete(*self._tree.get_children())
        if not self._app.ftp.connected:
            return

        try:
            items = self._app.ftp.list_dir()
            # 更新路径
            try:
                current_path = self._app.ftp.pwd()
                self._path_var.set(current_path)
            except Exception:
                pass

            # 排序：文件夹在前
            dirs = [i for i in items if i['is_dir']]
            files = [i for i in items if not i['is_dir']]
            dirs.sort(key=lambda x: x['name'].lower())
            files.sort(key=lambda x: x['name'].lower())

            for item in dirs + files:
                icon = '📁 ' if item['is_dir'] else '📄 '
                size_str = '' if item['is_dir'] else format_size(item['size'])
                self._tree.insert('', tk.END, values=(
                    icon + item['name'], size_str,
                    item.get('date', ''), item.get('permissions', '')
                ), tags=('dir' if item['is_dir'] else 'file',))

            self._tree.tag_configure('dir', foreground='#0066CC')
            self._tree.tag_configure('file', foreground='#333333')

        except FTPError as e:
            self._app.log(f'[错误] {e}')
        except Exception as e:
            self._app.log(f'[错误] 刷新远程目录失败: {e}')

        self._update_status()

    def _get_selected_items(self) -> list[dict]:
        """获取当前选中的远程文件/目录信息"""
        selected = []
        for item_id in self._tree.selection():
            values = self._tree.item(item_id, 'values')
            tags = self._tree.item(item_id, 'tags')
            if values:
                raw_name = values[0]
                name = raw_name[2:] if raw_name.startswith(('📁 ', '📄 ')) else raw_name
                selected.append({
                    'name': name,
                    'is_dir': 'dir' in tags,
                    'size_str': values[1] if len(values) > 1 else '',
                    'date': values[2] if len(values) > 2 else '',
                    'perms': values[3] if len(values) > 3 else ''
                })
        return selected

    def _on_double_click(self, event):
        """双击处理：文件夹则进入，文件则下载"""
        items = self._get_selected_items()
        if not items:
            return
        item = items[0]
        if item['is_dir']:
            self._navigate_to(item['name'])
        else:
            # 下载文件
            local_dir = self._app.local_browser.get_current_dir()
            local_path = os.path.join(local_dir, item['name'])

            # 检查是否存在断点续传
            if os.path.exists(local_path):
                existing_size = os.path.getsize(local_path)
                # 获取远程文件大小
                try:
                    remote_size = self._app.ftp.size(item['name'])
                    if remote_size and existing_size < remote_size:
                        ans = messagebox.askyesnocancel(
                            '断点续传',
                            f'本地文件 "{item["name"]}" 已存在但不完整。\n'
                            f'已传输: {format_size(existing_size)} / {format_size(remote_size)}\n\n'
                            f'选择"是"继续下载（断点续传）\n'
                            f'选择"否"覆盖重新下载\n'
                            f'选择"取消"跳过'
                        )
                        if ans is True:   # 断点续传
                            self._app.start_download(item['name'], local_path, resume_pos=existing_size)
                            return
                        elif ans is False:  # 覆盖
                            pass
                        else:               # 取消
                            return
                except Exception:
                    pass

            self._app.start_download(item['name'], local_path)

    def _on_right_click(self, event):
        """右键菜单"""
        items = self._get_selected_items()
        menu = tk.Menu(self, tearoff=0)
        if items:
            menu.add_command(label='下载', command=lambda: self._download_items(items))
            menu.add_separator()
            menu.add_command(label='重命名', command=lambda: self._rename_item(items[0]))
            menu.add_command(label='删除', command=lambda: self._delete_items(items))
        menu.add_separator()
        menu.add_command(label='新建文件夹...', command=self._new_folder)
        menu.add_command(label='刷新', command=self._refresh)
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    def _download_items(self, items):
        local_dir = self._app.local_browser.get_current_dir()
        for item in items:
            if not item['is_dir']:
                local_path = os.path.join(local_dir, item['name'])
                self._app.start_download(item['name'], local_path)

    def _rename_item(self, item):
        new_name = simpledialog.askstring('重命名', '新名称:', initialvalue=item['name'], parent=self)
        if new_name and new_name != item['name']:
            self._app.run_ftp_operation(
                lambda: self._app.ftp.rename(item['name'], new_name),
                on_done=lambda: self._refresh()
            )

    def _delete_items(self, items):
        names = ', '.join(i['name'] for i in items)
        if messagebox.askyesno('确认删除', f'确定要删除以下远程文件/目录吗？\n\n{names}',
                               parent=self):
            def _del():
                for item in items:
                    if item['is_dir']:
                        self._app.ftp.rmdir(item['name'])
                    else:
                        self._app.ftp.delete(item['name'])

            self._app.run_ftp_operation(_del, on_done=lambda: self._refresh())

    def _navigate_to(self, path: str):
        """导航到远程目录"""
        if not self._app.ftp.connected:
            return

        def _nav():
            self._app.ftp.cwd(path)
            return self._app.ftp.pwd()

        def on_done():
            self._refresh()

        self._app.run_ftp_operation(_nav, on_done=on_done)

    def _go_up(self):
        """返回上级目录"""
        if not self._app.ftp.connected:
            return

        def _up():
            self._app.ftp.cdup()
            return self._app.ftp.pwd()

        self._app.run_ftp_operation(_up, on_done=lambda: self._refresh())

    def _new_folder(self):
        """在远程服务器新建文件夹"""
        if not self._app.ftp.connected:
            messagebox.showinfo('提示', '请先连接到 FTP 服务器')
            return

        name = simpledialog.askstring('新建文件夹', '请输入文件夹名称:', parent=self)
        if name:
            def _mk():
                self._app.ftp.mkdir(name)
            self._app.run_ftp_operation(_mk, on_done=lambda: self._refresh())

    def _update_status(self):
        count = len(self._tree.get_children())
        self._app.set_status_right(f'远程: {count} 个项目')

    def force_refresh(self):
        """外部调用刷新"""
        self._refresh()


# ==================== 传输面板 ====================

class TransferPanel(ttk.LabelFrame):
    """传输队列面板"""

    def __init__(self, parent, app, **kwargs):
        super().__init__(parent, text='传输队列', **kwargs)
        self._app = app
        self._transfer_widgets = {}  # transfer_id -> widget dict

        self._build_ui()

    def _build_ui(self):
        # 工具栏
        toolbar = ttk.Frame(self)
        toolbar.pack(fill=tk.X, padx=2, pady=1)

        ttk.Button(toolbar, text='清空已完成', command=self._clear_completed,
                   width=12).pack(side=tk.RIGHT, padx=2)

        # 可滚动的传输列表
        canvas = tk.Canvas(self, height=100, highlightthickness=0)
        scrollbar = ttk.Scrollbar(self, orient=tk.VERTICAL, command=canvas.yview)
        self._scroll_frame = ttk.Frame(canvas)

        self._scroll_frame.bind('<Configure>',
                                lambda e: canvas.configure(scrollregion=canvas.bbox('all')))

        canvas.create_window((0, 0), window=self._scroll_frame, anchor='nw')
        canvas.configure(yscrollcommand=scrollbar.set)

        canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)

        # 鼠标滚轮支持
        def _on_mousewheel(event):
            canvas.yview_scroll(int(-1 * (event.delta / 120)), 'units')

        canvas.bind_all('<MouseWheel>', _on_mousewheel, add='+')

    def add_transfer(self, transfer_id: int, filename: str, direction: str, total_size: int):
        """添加一个传输任务到面板"""
        frame = ttk.Frame(self._scroll_frame, relief=tk.GROOVE, borderwidth=1)
        frame.pack(fill=tk.X, padx=2, pady=1)

        # 方向图标
        arrow = '⬇' if direction == 'download' else '⬆'
        dir_label = ttk.Label(frame, text=arrow, font=('', 14))
        dir_label.pack(side=tk.LEFT, padx=(4, 0))

        # 文件名
        name_label = ttk.Label(frame, text=filename, width=25, anchor=tk.W)
        name_label.pack(side=tk.LEFT, padx=4)

        # 进度条
        progress = ttk.Progressbar(frame, mode='determinate', length=200)
        progress.pack(side=tk.LEFT, padx=4, fill=tk.X, expand=True)

        # 进度文字
        progress_label = ttk.Label(frame, text='等待中...', width=16, anchor=tk.CENTER)
        progress_label.pack(side=tk.LEFT, padx=2)

        # 速度
        speed_label = ttk.Label(frame, text='', width=10, anchor=tk.CENTER)
        speed_label.pack(side=tk.LEFT, padx=2)

        # 取消按钮
        cancel_btn = ttk.Button(frame, text='✕', width=2,
                                command=lambda: self._app.cancel_transfer(transfer_id))
        cancel_btn.pack(side=tk.RIGHT, padx=(0, 4))

        self._transfer_widgets[transfer_id] = {
            'frame': frame,
            'name_label': name_label,
            'progress': progress,
            'progress_label': progress_label,
            'speed_label': speed_label,
            'cancel_btn': cancel_btn,
            'last_bytes': 0,
            'last_time': time.time()
        }

    def update_progress(self, transfer_id: int, bytes_done: int, total_bytes: int):
        """更新传输进度"""
        if transfer_id not in self._transfer_widgets:
            return

        w = self._transfer_widgets[transfer_id]
        now = time.time()

        if total_bytes and total_bytes > 0:
            pct = min(100, int(bytes_done / total_bytes * 100))
            w['progress']['value'] = pct
            w['progress_label']['text'] = f'{pct}%  {format_size(bytes_done)}/{format_size(total_bytes)}'
        else:
            w['progress_label']['text'] = f'{format_size(bytes_done)} (大小未知)'

        # 计算速度
        elapsed = now - w['last_time']
        if elapsed >= 1.0:
            delta = bytes_done - w['last_bytes']
            speed = delta / elapsed if elapsed > 0 else 0
            w['speed_label']['text'] = format_speed(speed)
            w['last_bytes'] = bytes_done
            w['last_time'] = now

    def set_completed(self, transfer_id: int, success: bool, message: str = ''):
        """标记传输完成或失败"""
        if transfer_id not in self._transfer_widgets:
            return

        w = self._transfer_widgets[transfer_id]
        if success:
            w['progress_label']['text'] = '✅ 完成'
            w['progress']['value'] = 100
        else:
            w['progress_label']['text'] = f'❌ {message}'
        w['cancel_btn']['state'] = 'disabled'
        w['speed_label']['text'] = ''

    def remove_transfer(self, transfer_id: int):
        """移除传输条目"""
        if transfer_id in self._transfer_widgets:
            w = self._transfer_widgets[transfer_id]
            w['frame'].destroy()
            del self._transfer_widgets[transfer_id]

    def _clear_completed(self):
        """清除已完成的传输"""
        to_remove = []
        for tid, w in self._transfer_widgets.items():
            text = w['progress_label']['text']
            if text.startswith('✅') or text.startswith('❌'):
                to_remove.append(tid)
        for tid in to_remove:
            self.remove_transfer(tid)


# ==================== 日志面板 ====================

class LogPanel(ttk.LabelFrame):
    """FTP 日志面板"""

    def __init__(self, parent, **kwargs):
        super().__init__(parent, text='FTP 日志', **kwargs)

        self._text = tk.Text(self, height=6, wrap=tk.NONE,
                             font=('Consolas', 9),
                             bg='#1E1E1E', fg='#D4D4D4',
                             insertbackground='white')
        self._text.pack(fill=tk.BOTH, expand=True, padx=2, pady=2)

        # 水平滚动条
        hsb = ttk.Scrollbar(self, orient=tk.HORIZONTAL, command=self._text.xview)
        self._text.configure(xscrollcommand=hsb.set)
        hsb.pack(fill=tk.X, padx=2)

        # 垂直滚动条
        vsb = ttk.Scrollbar(self, orient=tk.VERTICAL, command=self._text.yview)
        self._text.configure(yscrollcommand=vsb.set)
        vsb.pack(side=tk.RIGHT, fill=tk.Y, pady=2)

        # 配置文本标签颜色
        self._text.tag_configure('send', foreground='#569CD6')     # 蓝色 - 发送
        self._text.tag_configure('recv', foreground='#6A9955')     # 绿色 - 接收
        self._text.tag_configure('info', foreground='#CE9178')     # 橙色 - 信息
        self._text.tag_configure('error', foreground='#F44747')    # 红色 - 错误

        # 自动滚动到底部
        self._auto_scroll = True

    def add_log(self, message: str):
        """添加日志条目"""
        self._text.insert(tk.END, message + '\n')
        if self._auto_scroll:
            self._text.see(tk.END)

    def add_command(self, cmd: str):
        """添加已发送的命令"""
        self._text.insert(tk.END, f'>> {cmd}\n', 'send')
        if self._auto_scroll:
            self._text.see(tk.END)

    def add_response(self, resp: str):
        """添加服务器响应"""
        self._text.insert(tk.END, f'<< {resp}\n', 'recv')
        if self._auto_scroll:
            self._text.see(tk.END)

    def add_info(self, msg: str):
        """添加信息消息"""
        self._text.insert(tk.END, f'[i] {msg}\n', 'info')
        if self._auto_scroll:
            self._text.see(tk.END)

    def add_error(self, msg: str):
        """添加错误消息"""
        self._text.insert(tk.END, f'[!] {msg}\n', 'error')
        if self._auto_scroll:
            self._text.see(tk.END)

    def clear(self):
        """清空日志"""
        self._text.delete('1.0', tk.END)


# ==================== 连接对话框 ====================

class ConnectionDialog(tk.Toplevel):
    """连接历史选择对话框"""

    def __init__(self, parent, db: Database, on_select):
        super().__init__(parent)
        self.title('连接历史')
        self.geometry('500x300')
        self._db = db
        self._on_select = on_select

        self._build_ui()
        self.transient(parent)
        self.grab_set()

    def _build_ui(self):
        columns = ('host', 'port', 'username', 'last_used')
        self._tree = ttk.Treeview(self, columns=columns, show='headings')
        self._tree.heading('host', text='主机')
        self._tree.heading('port', text='端口')
        self._tree.heading('username', text='用户名')
        self._tree.heading('last_used', text='最后使用')

        self._tree.column('host', width=180)
        self._tree.column('port', width=60)
        self._tree.column('username', width=120)
        self._tree.column('last_used', width=120)

        self._tree.pack(fill=tk.BOTH, expand=True, padx=5, pady=5)

        # 加载历史记录
        for conn in self._db.get_connections():
            self._tree.insert('', tk.END, values=(
                conn['host'], conn['port'], conn['username'], conn['last_used']
            ), iid=str(conn['id']))

        # 按钮
        btn_frame = ttk.Frame(self)
        btn_frame.pack(fill=tk.X, padx=5, pady=5)

        ttk.Button(btn_frame, text='选择', command=self._select).pack(side=tk.RIGHT, padx=2)
        ttk.Button(btn_frame, text='删除', command=self._delete).pack(side=tk.RIGHT, padx=2)
        ttk.Button(btn_frame, text='取消', command=self.destroy).pack(side=tk.RIGHT, padx=2)

        self._tree.bind('<Double-1>', lambda e: self._select())

    def _select(self):
        selection = self._tree.selection()
        if selection:
            conn_id = int(selection[0])
            # 找到对应的连接信息
            for conn in self._db.get_connections():
                if conn['id'] == conn_id:
                    self._on_select(conn)
                    break
        self.destroy()

    def _delete(self):
        selection = self._tree.selection()
        if selection:
            conn_id = int(selection[0])
            self._db.delete_connection(conn_id)
            self._tree.delete(selection[0])


# ==================== 主应用窗口 ====================

class FTPClientApp:
    """FTP 客户端主应用"""

    def __init__(self):
        self.root = tk.Tk()
        self.root.title('FTP 客户端 — 计算机网络实践')
        self.root.geometry('1200x750')
        self.root.minsize(800, 500)

        # 核心组件
        self.ftp = FTPClient()
        self.db = Database()

        # 消息队列（线程安全）
        self.message_queue = queue.Queue()

        # 传输管理
        self._transfer_counter = 0
        self._transfers = {}        # transfer_id -> thread info
        self._transfer_lock = threading.Lock()

        # 设置 FTP 日志回调
        self.ftp.set_log_callback(self._on_ftp_log)

        # 构建界面
        self._build_ui()

        # 开始轮询消息队列
        self._poll_queue()

        # 窗口关闭处理
        self.root.protocol('WM_DELETE_WINDOW', self._on_close)

    # ==================== FTP 日志回调 ====================

    def _on_ftp_log(self, msg: str):
        """FTP 模块日志回调（在后台线程中调用）"""
        self.message_queue.put(('ftp_log', msg))

    # ==================== 界面构建 ====================

    def _build_ui(self):
        # ---- 连接栏 ----
        conn_frame = ttk.Frame(self.root, padding=4)
        conn_frame.pack(fill=tk.X)

        ttk.Label(conn_frame, text='主机:').pack(side=tk.LEFT)
        self._host_var = tk.StringVar(value='')
        host_entry = ttk.Entry(conn_frame, textvariable=self._host_var, width=20)
        host_entry.pack(side=tk.LEFT, padx=(2, 6))

        ttk.Label(conn_frame, text='端口:').pack(side=tk.LEFT)
        self._port_var = tk.StringVar(value='21')
        port_entry = ttk.Entry(conn_frame, textvariable=self._port_var, width=6)
        port_entry.pack(side=tk.LEFT, padx=(2, 6))

        ttk.Label(conn_frame, text='用户:').pack(side=tk.LEFT)
        self._user_var = tk.StringVar(value='anonymous')
        user_entry = ttk.Entry(conn_frame, textvariable=self._user_var, width=14)
        user_entry.pack(side=tk.LEFT, padx=(2, 6))

        ttk.Label(conn_frame, text='密码:').pack(side=tk.LEFT)
        self._pass_var = tk.StringVar()
        pass_entry = ttk.Entry(conn_frame, textvariable=self._pass_var, show='*', width=14)
        pass_entry.pack(side=tk.LEFT, padx=(2, 6))

        ttk.Label(conn_frame, text='编码:').pack(side=tk.LEFT)
        self._encoding_var = tk.StringVar(value='utf-8')
        encoding_cb = ttk.Combobox(conn_frame, textvariable=self._encoding_var, values=['utf-8', 'gbk'], width=6, state='readonly')
        encoding_cb.pack(side=tk.LEFT, padx=(2, 6))

        self._conn_btn = ttk.Button(conn_frame, text='🔗 连接', command=self._toggle_connection)
        self._conn_btn.pack(side=tk.LEFT, padx=2)

        ttk.Button(conn_frame, text='历史▾', command=self._show_connection_history,
                   width=6).pack(side=tk.LEFT, padx=2)

        # 连接状态指示
        self._status_label = ttk.Label(conn_frame, text='● 未连接', foreground='gray')
        self._status_label.pack(side=tk.RIGHT, padx=4)

        # ---- 底部状态栏（必须在浏览器之前创建） ----
        status_bar = ttk.Frame(self.root, relief=tk.SUNKEN)
        status_bar.pack(fill=tk.X, side=tk.BOTTOM)

        self._status_left = ttk.Label(status_bar, text='本地: 就绪', padding=(4, 1))
        self._status_left.pack(side=tk.LEFT)
        self._status_right = ttk.Label(status_bar, text='远程: 未连接', padding=(4, 1))

        # ---- 主面板（PanedWindow 分割左右） ----
        main_pw = ttk.PanedWindow(self.root, orient=tk.HORIZONTAL)
        main_pw.pack(fill=tk.BOTH, expand=True, padx=4, pady=2)

        # 左侧：本地浏览器
        local_frame = ttk.LabelFrame(main_pw, text='本地文件')
        self.local_browser = LocalBrowser(local_frame, self)
        self.local_browser.pack(fill=tk.BOTH, expand=True)
        main_pw.add(local_frame, weight=1)

        # 右侧：远程浏览器
        remote_frame = ttk.LabelFrame(main_pw, text='远程文件 (FTP)')
        self.remote_browser = RemoteBrowser(remote_frame, self)
        self.remote_browser.pack(fill=tk.BOTH, expand=True)
        main_pw.add(remote_frame, weight=1)

        # ---- 传输队列 ----
        self.transfer_panel = TransferPanel(self.root, self)
        self.transfer_panel.pack(fill=tk.X, padx=4, pady=2)

        # ---- 日志面板 ----
        self.log_panel = LogPanel(self.root)
        self.log_panel.pack(fill=tk.BOTH, expand=True, padx=4, pady=(2, 4))
        self._status_right.pack(side=tk.RIGHT)

    # ==================== 消息队列处理 ====================

    def _poll_queue(self):
        """轮询消息队列，在主线程中更新 UI"""
        try:
            while True:
                msg = self.message_queue.get_nowait()
                self._process_message(msg)
        except queue.Empty:
            pass
        self.root.after(100, self._poll_queue)

    def _process_message(self, msg: tuple):
        """处理消息队列中的消息"""
        msg_type = msg[0]

        if msg_type == 'ftp_log':
            # ('ftp_log', raw_message)
            raw = msg[1]
            if raw.startswith('>>'):
                self.log_panel.add_command(raw[2:].strip())
            elif raw.startswith('<<'):
                self.log_panel.add_response(raw[2:].strip())
            else:
                self.log_panel.add_info(raw)

        elif msg_type == 'log':
            self.log_panel.add_info(msg[1])

        elif msg_type == 'error':
            self.log_panel.add_error(msg[1])
            messagebox.showerror('错误', msg[1], parent=self.root)

        elif msg_type == 'progress':
            # ('progress', transfer_id, bytes_done, total_bytes)
            self.transfer_panel.update_progress(msg[1], msg[2], msg[3] if msg[3] else 0)

        elif msg_type == 'transfer_done':
            # ('transfer_done', transfer_id, success, message)
            tid, success, message = msg[1], msg[2], msg[3]
            self.transfer_panel.set_completed(tid, success, message)
            with self._transfer_lock:
                if tid in self._transfers:
                    del self._transfers[tid]

        elif msg_type == 'connected':
            self._update_connection_state(True)

        elif msg_type == 'disconnected':
            self._update_connection_state(False)

        elif msg_type == 'refresh_remote':
            self.remote_browser.force_refresh()

        elif msg_type == 'resume_prompt':
            # ('resume_prompt', local_path, remote_path, direction, transferred, total, host, port, user, pass)
            self._handle_resume_prompt(msg)

    def _handle_resume_prompt(self, msg):
        """处理断点续传提示"""
        _, local_path, remote_path, direction, transferred, total, host, port, username, password = msg
        filename = os.path.basename(local_path)

        ans = messagebox.askyesno(
            '断点续传',
            f'检测到未完成的传输任务:\n\n'
            f'文件: {filename}\n'
            f'方向: {"上传" if direction == "upload" else "下载"}\n'
            f'已传输: {format_size(transferred)} / {format_size(total)}\n'
            f'服务器: {host}:{port}\n\n'
            f'是否继续传输？'
        )
        if ans:
            if direction == 'download':
                self.start_download(remote_path, local_path, resume_pos=transferred)
            else:
                self.start_upload(local_path, remote_path, resume_pos=transferred)

    # ==================== 连接管理 ====================

    def _toggle_connection(self):
        """连接/断开切换"""
        if self.ftp.connected:
            self._disconnect()
        else:
            self._connect()

    def _connect(self):
        """连接到 FTP 服务器"""
        host = self._host_var.get().strip()
        port_str = self._port_var.get().strip()
        username = self._user_var.get().strip()
        password = self._pass_var.get()

        self.ftp.encoding = self._encoding_var.get()

        if not host:
            messagebox.showwarning('输入错误', '请输入 FTP 服务器地址')
            return

        try:
            port = int(port_str) if port_str else 21
        except ValueError:
            messagebox.showwarning('输入错误', '端口号必须是数字')
            return

        self._conn_btn['state'] = 'disabled'
        self._conn_btn['text'] = '连接中...'
        self._status_label['text'] = '● 连接中...'
        self._status_label['foreground'] = 'orange'

        def _do_connect():
            try:
                self.ftp.connect(host, port)
                self.ftp.login(username, password if password else 'guest')
                self.message_queue.put(('connected',))
                self.log(f'已连接到 {host}:{port}')
                # 保存连接历史
                self.db.save_connection(host, port, username, password)
                # 检查断点续传任务
                self._check_resume_tasks(host, port, username, password)
            except Exception as e:
                self.message_queue.put(('error', f'连接失败: {e}'))
                self.message_queue.put(('disconnected',))
                try:
                    self.ftp.quit()
                except Exception:
                    pass

        threading.Thread(target=_do_connect, daemon=True).start()

    def _disconnect(self):
        """断开连接"""
        self.ftp.quit()
        self._update_connection_state(False)
        self.log('已断开连接')

    def _update_connection_state(self, connected: bool):
        """更新连接状态 UI"""
        if connected:
            self._conn_btn['text'] = '🔌 断开'
            self._conn_btn['state'] = 'normal'
            self._status_label['text'] = '● 已连接'
            self._status_label['foreground'] = 'green'
            self.set_status_right('远程: 已连接')
            self.remote_browser.force_refresh()
        else:
            self._conn_btn['text'] = '🔗 连接'
            self._conn_btn['state'] = 'normal'
            self._status_label['text'] = '● 未连接'
            self._status_label['foreground'] = 'gray'
            self.set_status_right('远程: 未连接')

    def _show_connection_history(self):
        """显示连接历史对话框"""
        def on_select(conn):
            self._host_var.set(conn['host'])
            self._port_var.set(str(conn['port']))
            self._user_var.set(conn['username'])
            self._pass_var.set(conn.get('password', ''))
            self._connect()

        ConnectionDialog(self.root, self.db, on_select)

    def _check_resume_tasks(self, host: str, port: int, username: str, password: str):
        """检查是否有该服务器的断点续传任务"""
        tasks = self.db.get_resume_tasks(host)
        for task in tasks:
            self.message_queue.put((
                'resume_prompt',
                task['local_path'],
                task['remote_path'],
                task['direction'],
                task['transferred_bytes'],
                task['file_size'] or 0,
                task['server_host'],
                task['server_port'],
                task.get('username', ''),
                task.get('password', '')
            ))

    # ==================== 传输管理 ====================

    def start_download(self, remote_path: str, local_path: str, resume_pos: int = 0):
        """开始下载任务"""
        tid = self._next_transfer_id()
        filename = os.path.basename(local_path) or remote_path

        self.transfer_panel.add_transfer(tid, filename, 'download', 0)

        cancel_event = threading.Event()
        with self._transfer_lock:
            self._transfers[tid] = {
                'cancel_event': cancel_event,
                'local_path': local_path,
                'remote_path': remote_path,
                'direction': 'download'
            }

        def _progress_cb(bytes_done, total):
            if cancel_event.is_set():
                # 保存断点续传状态
                self.db.save_resume_task(
                    local_path, remote_path, 'download',
                    total if total else 0, bytes_done,
                    self.ftp.host, self.ftp.port,
                    self._user_var.get(), self._pass_var.get()
                )
            self.message_queue.put(('progress', tid, bytes_done, total))

        def _run():
            try:
                self.ftp.download(remote_path, local_path,
                                  progress_cb=_progress_cb,
                                  resume_pos=resume_pos,
                                  cancel_event=cancel_event)
                self.db.add_transfer(local_path, remote_path, 'download',
                                     os.path.getsize(local_path) if os.path.exists(local_path) else 0,
                                     status='completed', server_host=self.ftp.host)
                self.message_queue.put(('transfer_done', tid, True, ''))
            except Exception as e:
                # 如果不是用户取消，保存断点续传状态
                if not cancel_event.is_set():
                    try:
                        transferred = os.path.getsize(local_path) if os.path.exists(local_path) else 0
                        self.db.save_resume_task(
                            local_path, remote_path, 'download',
                            0, transferred,
                            self.ftp.host, self.ftp.port,
                            self._user_var.get(), self._pass_var.get()
                        )
                    except Exception:
                        pass
                self.db.add_transfer(local_path, remote_path, 'download', 0,
                                     status='cancelled' if cancel_event.is_set() else 'failed',
                                     server_host=self.ftp.host)
                self.message_queue.put(('transfer_done', tid, False, str(e)))

        threading.Thread(target=_run, daemon=True).start()

    def start_upload(self, local_path: str, remote_path: str, resume_pos: int = 0):
        """开始上传任务"""
        tid = self._next_transfer_id()
        filename = os.path.basename(local_path)

        total_size = os.path.getsize(local_path) if os.path.exists(local_path) else 0
        self.transfer_panel.add_transfer(tid, filename, 'upload', total_size)

        cancel_event = threading.Event()
        with self._transfer_lock:
            self._transfers[tid] = {
                'cancel_event': cancel_event,
                'local_path': local_path,
                'remote_path': remote_path,
                'direction': 'upload'
            }

        def _progress_cb(bytes_done, total):
            if cancel_event.is_set():
                self.db.save_resume_task(
                    local_path, remote_path, 'upload',
                    total if total else 0, bytes_done,
                    self.ftp.host, self.ftp.port,
                    self._user_var.get(), self._pass_var.get()
                )
            self.message_queue.put(('progress', tid, bytes_done, total))

        def _run():
            try:
                self.ftp.upload(local_path, remote_path,
                                progress_cb=_progress_cb,
                                resume_pos=resume_pos,
                                cancel_event=cancel_event)
                self.db.add_transfer(local_path, remote_path, 'upload', total_size,
                                     status='completed', server_host=self.ftp.host)
                self.message_queue.put(('transfer_done', tid, True, ''))
                self.message_queue.put(('refresh_remote',))
            except Exception as e:
                if not cancel_event.is_set():
                    try:
                        self.db.save_resume_task(
                            local_path, remote_path, 'upload',
                            total_size, 0,
                            self.ftp.host, self.ftp.port,
                            self._user_var.get(), self._pass_var.get()
                        )
                    except Exception:
                        pass
                self.db.add_transfer(local_path, remote_path, 'upload', total_size,
                                     status='cancelled' if cancel_event.is_set() else 'failed',
                                     server_host=self.ftp.host)
                self.message_queue.put(('transfer_done', tid, False, str(e)))

        threading.Thread(target=_run, daemon=True).start()

    def cancel_transfer(self, transfer_id: int):
        """取消传输"""
        with self._transfer_lock:
            if transfer_id in self._transfers:
                self._transfers[transfer_id]['cancel_event'].set()
                self.transfer_panel.set_completed(transfer_id, False, '已取消')

    def _next_transfer_id(self) -> int:
        self._transfer_counter += 1
        return self._transfer_counter

    # ==================== FTP 后台操作 ====================

    def run_ftp_operation(self, operation, on_done=None):
        """在后台线程中执行 FTP 操作"""
        def _run():
            try:
                result = operation()
                self.message_queue.put(('log', '操作成功'))
                if on_done:
                    self.root.after(0, on_done)
                return result
            except FTPError as e:
                self.message_queue.put(('error', str(e)))
            except Exception as e:
                self.message_queue.put(('error', f'操作失败: {e}'))

        threading.Thread(target=_run, daemon=True).start()

    # ==================== 日志快捷方法 ====================

    def log(self, msg: str):
        self.log_panel.add_info(msg)

    # ==================== 状态栏 ====================

    def set_status_left(self, text: str):
        self._status_left['text'] = text

    def set_status_right(self, text: str):
        self._status_right['text'] = text

    # ==================== 应用生命周期 ====================

    def run(self):
        """启动 GUI 主循环"""
        self.root.mainloop()

    def _on_close(self):
        """窗口关闭处理"""
        # 断开 FTP 连接
        if self.ftp.connected:
            try:
                self.ftp.quit()
            except Exception:
                pass

        # 关闭数据库
        self.db.close()

        # 销毁窗口
        self.root.destroy()


# ==================== 入口 ====================

if __name__ == '__main__':
    app = FTPClientApp()
    app.run()
