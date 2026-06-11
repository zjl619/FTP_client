"""
FTP 客户端 — 主入口

使用方法:
    python main.py

所有依赖均为 Python 标准库，无需额外安装。
"""

from gui import FTPClientApp


if __name__ == '__main__':
    app = FTPClientApp()
    app.run()
