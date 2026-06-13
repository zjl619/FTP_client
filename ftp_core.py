"""
FTP 协议核心实现 — 基于 socket 编程，不依赖 ftplib

实现 RFC 959 FTP 协议子集：
- 控制连接 + 被动模式数据连接
- 登录认证、目录浏览、文件上传/下载
- 断点续传（REST + RETR / APPE）
- 文件/目录删除、创建、重命名
"""

import socket
import threading
import re
import os
import time


class FTPError(Exception):
    """FTP 协议错误"""
    pass


class FTPClient:
    """FTP 客户端核心类，完全基于 socket 实现 FTP 协议"""

    def __init__(self):
        self._control_sock: socket.socket | None = None
        self._lock = threading.Lock()        # 控制连接锁，保证线程安全
        self._log_cb = None                   # 日志回调函数
        self._timeout = 30                    # socket 超时（秒）
        self._host = ''
        self._port = 21
        self.encoding = 'utf-8'

    # ==================== 日志回调 ====================

    def set_log_callback(self, callback):
        """设置日志回调，用于 GUI 显示 FTP 命令/响应"""
        self._log_cb = callback

    def _log(self, msg: str, direction: str = ''):
        if self._log_cb:
            self._log_cb(f"{direction} {msg}".strip())

    # ==================== 连接属性 ====================

    @property
    def connected(self) -> bool:
        return self._control_sock is not None

    @property
    def host(self) -> str:
        return self._host

    @property
    def port(self) -> int:
        return self._port

    # ==================== 底层通信 ====================
    '''
    def _send_cmd(self, cmd: str):
        """通过控制连接发送 FTP 命令（CRLF 结尾）"""
        data = (cmd + '\r\n').encode('utf-8')
        self._log(cmd, '>>')
        self._control_sock.sendall(data)
    '''
    def _send_cmd(self, cmd: str):
        """通过控制连接发送 FTP 命令（CRLF 结尾）"""
        # 修改下行：将 'utf-8' 替换为 self.encoding
        data = (cmd + '\r\n').encode(self.encoding)
        self._log(cmd, '>>')
        self._control_sock.sendall(data)

    '''
    def _read_line(self) -> str:
        """从控制连接读取一行"""
        data = b''
        while not data.endswith(b'\n'):
            chunk = self._control_sock.recv(1)
            if not chunk:
                raise FTPError("控制连接已关闭")
            data += chunk
        return data.decode('utf-8', errors='replace').strip()
    '''
    def _read_line(self) -> str:
        """从控制连接读取一行"""
        data = b''
        while not data.endswith(b'\n'):
            chunk = self._control_sock.recv(1)
            if not chunk:
                raise FTPError("控制连接已关闭")
            data += chunk
        # 修改下行：将 'utf-8' 替换为 self.encoding
        return data.decode(self.encoding, errors='replace').strip()

    def _get_response(self) -> str:
        """
        读取 FTP 响应，处理多行响应（格式：nnn-... \n nnn ...）
        返回完整的响应文本
        """
        lines = []
        first_line = self._read_line()
        lines.append(first_line)
        self._log(first_line, '<<')

        # 检查是否为多行响应（第 4 个字符是 '-'）
        if len(first_line) >= 4 and first_line[3] == '-':
            code = first_line[:3]
            while True:
                line = self._read_line()
                lines.append(line)
                self._log(line, '<<')
                # 以 "nnn " 开头的行表示多行响应结束
                if line.startswith(code + ' '):
                    break

        return '\n'.join(lines)

    def _response_code(self, resp: str) -> str:
        """获取响应的状态码（前 3 个字符）"""
        return resp[:3] if resp else ''

    def _assert_code(self, resp: str, expected_prefix: str, error_msg: str = ''):
        """检查响应码是否匹配预期，不匹配则抛出异常"""
        code = self._response_code(resp)
        if not code.startswith(expected_prefix):
            msg = error_msg or f'命令失败'
            raise FTPError(f"{msg}: {resp}")

    # ==================== 连接管理 ====================

    def connect(self, host: str, port: int = 21) -> str:
        """
        建立到 FTP 服务器的控制连接，返回欢迎信息
        """
        self._host = host
        self._port = port
        self._control_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._control_sock.settimeout(self._timeout)
        self._control_sock.connect((host, port))
        resp = self._get_response()
        if not self._response_code(resp).startswith('2'):
            self._control_sock.close()
            self._control_sock = None
            raise FTPError(f"连接失败: {resp}")
        self._log(f"已连接到 {host}:{port}")
        return resp

    def login(self, username: str, password: str) -> str:
        """登录 FTP 服务器（USER + PASS），自动设置二进制传输模式"""
        with self._lock:
            # 发送用户名
            self._send_cmd(f'USER {username}')
            resp = self._get_response()
            code = self._response_code(resp)

            if code.startswith('2'):
                # 无需密码（匿名登录直接成功）
                pass
            elif code.startswith('3'):
                # 需要密码
                self._send_cmd(f'PASS {password}')
                resp = self._get_response()
            else:
                raise FTPError(f"登录失败（USER 被拒绝）: {resp}")

            self._assert_code(resp, '2', '登录失败')

            # 设置二进制传输模式（TYPE I）
            self._send_cmd('TYPE I')
            resp = self._get_response()
            self._assert_code(resp, '2', '设置二进制模式失败')

            self._log('登录成功')
            return resp

    def quit(self):
        """断开 FTP 连接"""
        if self._control_sock:
            try:
                self._send_cmd('QUIT')
                self._get_response()
            except Exception:
                pass
            finally:
                try:
                    self._control_sock.close()
                except Exception:
                    pass
                self._control_sock = None
                self._log('已断开连接')

    # ==================== 被动模式数据连接 ====================

    def _enter_pasv(self) -> tuple[str, int]:
        """
        进入被动模式 (PASV)，建立数据连接
        返回 (host, port)
        """
        self._send_cmd('PASV')
        resp = self._get_response()
        self._assert_code(resp, '2', 'PASV 失败')

        # 解析 PASV 响应: 227 Entering Passive Mode (h1,h2,h3,h4,p1,p2)
        match = re.search(r'(\d{1,3}),(\d{1,3}),(\d{1,3}),(\d{1,3}),(\d{1,3}),(\d{1,3})', resp)
        if not match:
            raise FTPError(f"无法解析 PASV 响应: {resp}")

        '''
        nums = [int(x) for x in match.groups()]
        host = f'{nums[0]}.{nums[1]}.{nums[2]}.{nums[3]}'
        port = nums[4] * 256 + nums[5]

        self._log(f'PASV → 数据通道: {host}:{port}')
        return host, port
        '''
        nums = [int(x) for x in match.groups()]
        host = f'{nums[0]}.{nums[1]}.{nums[2]}.{nums[3]}'
        port = nums[4] * 256 + nums[5]

        # 核心修复：兼容服务器返回 0.0.0.0 的特殊情况
        if host == '0.0.0.0':
            host = self.host  # 回退使用控制连接的真实 IP

        self._log(f'PASV → 数据通道: {host}:{port}')
        return host, port

    def _create_data_socket(self, host: str, port: int) -> socket.socket:
        """创建并连接到数据 socket"""
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(self._timeout)
        sock.connect((host, port))
        return sock

    # ==================== 目录操作 ====================

    def pwd(self) -> str:
        """获取当前工作目录"""
        with self._lock:
            self._send_cmd('PWD')
            resp = self._get_response()
            self._assert_code(resp, '2', 'PWD 失败')
            match = re.search(r'"(.+)"', resp)
            return match.group(1) if match else resp.split(' ', 1)[1] if ' ' in resp else ''

    def cwd(self, path: str) -> str:
        """切换工作目录"""
        with self._lock:
            self._send_cmd(f'CWD {path}')
            resp = self._get_response()
            self._assert_code(resp, '2', f'切换目录失败: {path}')
            return resp

    def cdup(self):
        """切换到上级目录"""
        with self._lock:
            self._send_cmd('CDUP')
            resp = self._get_response()
            self._assert_code(resp, '2', 'CDUP 失败')
            return resp

    def list_dir(self, path: str = '') -> list[dict]:
        """
        获取目录列表（PASV + LIST）
        返回文件信息字典列表: [{name, size, date, is_dir, permissions}, ...]
        """
        with self._lock:
            data_host, data_port = self._enter_pasv()
            data_sock = self._create_data_socket(data_host, data_port)

            # 发送 LIST 命令
            cmd = f'LIST {path}' if path else 'LIST'
            self._send_cmd(cmd)

            # 读取控制连接的初步响应 (150 / 125)
            resp = self._get_response()

            # 读取数据连接中的所有数据
            data = b''
            try:
                while True:
                    chunk = data_sock.recv(8192)
                    if not chunk:
                        break
                    data += chunk
            except socket.timeout:
                pass
            finally:
                data_sock.close()

            # 读取控制连接的最终响应 (226)
            resp_final = self._get_response()
            if self._response_code(resp_final).startswith(('4', '5')):
                raise FTPError(f"LIST 失败: {resp_final}")

            # 解析目录列表
            #items = self._parse_list_output(data.decode('utf-8', errors='replace'))
            items = self._parse_list_output(data.decode(self.encoding, errors='replace'))
            self._log(f'获取到 {len(items)} 个项目')
            return items

    # ==================== LIST 输出解析 ====================

    def _parse_list_output(self, text: str) -> list[dict]:
        """解析 LIST 命令的输出"""
        items = []
        for line in text.splitlines():
            line = line.strip()
            if not line or line.startswith('total '):
                continue
            item = self._parse_list_line(line)
            if item:
                items.append(item)
        return items

    def _parse_list_line(self, line: str) -> dict | None:
        """
        解析 LIST 输出的一行，支持 Unix 和 DOS 格式

        Unix 格式: -rw-r--r--  1 owner group   12345 Jan 01 12:34 name
        DOS 格式:  01-01-24  12:34PM      12345 name
        """
        parts = line.split()
        if len(parts) < 3:
            return None

        # 判断格式类型
        first = parts[0]
        if len(first) == 10 and first[0] in 'dl-':
            return self._parse_unix_line(line, parts)
        else:
            return self._parse_dos_line(line, parts)

    def _parse_unix_line(self, line: str, parts: list[str]) -> dict:
        """解析 Unix 风格的 LIST 行"""
        is_dir = parts[0][0] == 'd'
        perms = parts[0]

        # 找到数字字段（文件大小）的索引
        # 格式: perms links owner group size month day time/year name...
        size_idx = -1
        for i in range(4, len(parts)):
            if parts[i].isdigit():
                size_idx = i
                break

        if size_idx < 0:
            # 降级处理
            return {
                'name': parts[-1],
                'size': 0,
                'date': ' '.join(parts[5:8]) if len(parts) > 8 else '',
                'is_dir': is_dir,
                'permissions': perms
            }

        size = int(parts[size_idx])
        # 月、日、时间/年 位于 size 和 name 之间
        date_parts = parts[size_idx + 1:size_idx + 4]  # month day time/year
        date_str = ' '.join(date_parts) if len(date_parts) >= 3 else ' '.join(date_parts)
        name = ' '.join(parts[size_idx + 4:]) if size_idx + 4 < len(parts) else ''

        return {
            'name': name,
            'size': size,
            'date': date_str,
            'is_dir': is_dir,
            'permissions': perms
        }

    def _parse_dos_line(self, line: str, parts: list[str]) -> dict:
        """解析 DOS/Windows 风格的 LIST 行"""
        is_dir = '<DIR>' in parts

        # 日期: parts[0], 时间: parts[1]
        date_str = f'{parts[0]} {parts[1]}' if len(parts) >= 2 else ''

        if is_dir:
            dir_idx = parts.index('<DIR>')
            name = ' '.join(parts[dir_idx + 1:])
            size = 0
        else:
            # 格式: MM-DD-YY HH:MM[AP]M <size> <name...>
            if len(parts) >= 3:
                try:
                    size = int(parts[2].replace(',', ''))
                except ValueError:
                    size = 0
                name = ' '.join(parts[3:])
            else:
                size = 0
                name = parts[-1]

        return {
            'name': name,
            'size': size,
            'date': date_str,
            'is_dir': is_dir,
            'permissions': ''
        }

    # ==================== 文件信息 ====================

    def size(self, path: str) -> int | None:
        """获取远程文件大小（字节），失败返回 None"""
        with self._lock:
            try:
                self._send_cmd(f'SIZE {path}')
                resp = self._get_response()
                if self._response_code(resp).startswith('2'):
                    match = re.search(r'(\d+)', resp)
                    if match:
                        return int(match.group(1))
            except Exception:
                pass
            return None

    # ==================== 文件下载 ====================

    def download(self, remote_path: str, local_path: str,
                 progress_cb=None, resume_pos: int = 0,
                 cancel_event: threading.Event | None = None) -> int:
        """
        下载远程文件到本地

        Args:
            remote_path: 远程文件路径
            local_path:  本地保存路径
            progress_cb: 进度回调 (transferred_bytes, total_bytes)
            resume_pos:  断点续传起始位置（0 表示从头开始）
            cancel_event: 取消事件

        Returns:
            实际传输的字节数
        """
        bytes_transferred = resume_pos

        # 获取远程文件大小
        total_size = self.size(remote_path)
        if total_size and progress_cb:
            progress_cb(bytes_transferred, total_size + resume_pos)

        # 进入被动模式，建立数据连接
        data_host, data_port = self._enter_pasv()
        data_sock = self._create_data_socket(data_host, data_port)

        try:
            # 发送断点续传偏移量
            if resume_pos > 0:
                self._send_cmd(f'REST {resume_pos}')
                resp = self._get_response()
                # 350 = 服务器支持 REST，某些服务器也可能返回其他 3xx
                if not self._response_code(resp).startswith('3'):
                    raise FTPError(f"服务器不支持断点续传: {resp}")

            # 发送下载命令
            self._send_cmd(f'RETR {remote_path}')

            # 读取控制连接初步响应 (150/125)
            resp = self._get_response()
            if self._response_code(resp).startswith(('4', '5')):
                data_sock.close()
                raise FTPError(f"下载失败: {resp}")

            # 打开本地文件（追加模式用于断点续传）
            mode = 'ab' if resume_pos > 0 else 'wb'
            with open(local_path, mode) as f:
                while True:
                    if cancel_event and cancel_event.is_set():
                        self._log('下载已取消')
                        break
                    try:
                        chunk = data_sock.recv(65536)
                        if not chunk:
                            break
                        f.write(chunk)
                        bytes_transferred += len(chunk)
                        if progress_cb:
                            progress_cb(bytes_transferred, total_size + resume_pos if total_size else None)
                    except socket.timeout:
                        # 超时可能是传输完成
                        break

            # 关闭数据连接
            data_sock.close()

            # 读取控制连接最终响应 (226)
            resp_final = self._get_response()
            self._log(f'下载完成: {bytes_transferred} bytes')

        except Exception:
            data_sock.close()
            raise

        return bytes_transferred - resume_pos

    # ==================== 文件上传 ====================

    def upload(self, local_path: str, remote_path: str,
               progress_cb=None, resume_pos: int = 0,
               cancel_event: threading.Event | None = None) -> int:
        """
        上传本地文件到远程服务器

        Args:
            local_path:  本地文件路径
            remote_path: 远程保存路径
            progress_cb: 进度回调 (transferred_bytes, total_bytes)
            resume_pos:  断点续传起始位置（已有字节数，0 表示从头开始）
            cancel_event: 取消事件

        Returns:
            实际传输的字节数
        """
        if not os.path.isfile(local_path):
            raise FTPError(f"本地文件不存在: {local_path}")

        total_size = os.path.getsize(local_path)
        bytes_sent = 0

        # 进入被动模式
        data_host, data_port = self._enter_pasv()
        data_sock = self._create_data_socket(data_host, data_port)

        try:
            # 断点续传：使用 APPE（追加）或 REST + STOR
            if resume_pos > 0:
                # 尝试使用 STOR + REST（某些服务器不支持 APPE）
                self._send_cmd(f'REST {resume_pos}')
                resp = self._get_response()
                if self._response_code(resp).startswith('3'):
                    self._send_cmd(f'STOR {remote_path}')
                else:
                    # 不支持 REST，尝试 APPE（追加模式）
                    self._send_cmd(f'APPE {remote_path}')
            else:
                self._send_cmd(f'STOR {remote_path}')

            # 读取控制连接初步响应
            resp = self._get_response()
            if self._response_code(resp).startswith(('4', '5')):
                data_sock.close()
                raise FTPError(f"上传失败: {resp}")

            # 发送文件数据
            with open(local_path, 'rb') as f:
                f.seek(resume_pos)
                bytes_sent = resume_pos
                if progress_cb:
                    progress_cb(bytes_sent, total_size)

                while True:
                    if cancel_event and cancel_event.is_set():
                        self._log('上传已取消')
                        break
                    chunk = f.read(65536)
                    if not chunk:
                        break
                    data_sock.sendall(chunk)
                    bytes_sent += len(chunk)
                    if progress_cb:
                        progress_cb(bytes_sent, total_size)

            data_sock.close()

            # 读取最终响应
            resp_final = self._get_response()
            self._log(f'上传完成: {bytes_sent} bytes')

        except Exception:
            data_sock.close()
            raise

        return bytes_sent - resume_pos

    # ==================== 文件/目录操作 ====================

    def delete(self, path: str):
        """删除远程文件"""
        with self._lock:
            self._send_cmd(f'DELE {path}')
            resp = self._get_response()
            self._assert_code(resp, '2', f'删除文件失败: {path}')

    def mkdir(self, path: str):
        """创建远程目录"""
        with self._lock:
            self._send_cmd(f'MKD {path}')
            resp = self._get_response()
            self._assert_code(resp, '2', f'创建目录失败: {path}')

    def rmdir(self, path: str):
        """删除远程目录"""
        with self._lock:
            self._send_cmd(f'RMD {path}')
            resp = self._get_response()
            self._assert_code(resp, '2', f'删除目录失败: {path}')

    def rename(self, old_path: str, new_path: str):
        """重命名远程文件/目录"""
        with self._lock:
            self._send_cmd(f'RNFR {old_path}')
            resp = self._get_response()
            self._assert_code(resp, '3', f'RNFR 失败: {old_path}')

            self._send_cmd(f'RNTO {new_path}')
            resp = self._get_response()
            self._assert_code(resp, '2', f'RNTO 失败: {new_path}')

    def syst(self) -> str:
        """获取服务器系统类型"""
        with self._lock:
            self._send_cmd('SYST')
            resp = self._get_response()
            return resp

    def noop(self) -> bool:
        """发送 NOOP 保持连接活跃"""
        with self._lock:
            try:
                self._send_cmd('NOOP')
                resp = self._get_response()
                return self._response_code(resp).startswith('2')
            except Exception:
                return False
