"""Windows native app and folder opener for `open "<name>"` commands."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

_FOLDERS: dict[str, str] = {
    "downloads": "Downloads",
    "download": "Downloads",
    "下载": "Downloads",
    "下载目录": "Downloads",
    "下载文件夹": "Downloads",
    "desktop": "Desktop",
    "桌面": "Desktop",
    "桌面目录": "Desktop",
    "桌面文件夹": "Desktop",
    "documents": "Documents",
    "document": "Documents",
    "文档": "Documents",
    "我的文档": "Documents",
    "文档目录": "Documents",
    "文档文件夹": "Documents",
    "pictures": "Pictures",
    "photos": "Pictures",
    "图片": "Pictures",
    "图片目录": "Pictures",
    "图片文件夹": "Pictures",
    "相册": "Pictures",
    "screenshots": "Pictures/Screenshots",
    "屏幕截图": "Pictures/Screenshots",
    "截图文件夹": "Pictures/Screenshots",
    "music": "Music",
    "音乐": "Music",
    "音乐文件夹": "Music",
    "videos": "Videos",
    "视频": "Videos",
    "视频文件夹": "Videos",
    "favorites": "Favorites",
    "收藏夹": "Favorites",
    "home": "",
    "用户目录": "",
    "用户文件夹": "",
    "主目录": "",
    "家目录": "",
}

_SHELL_FOLDERS: dict[str, str] = {
    "此电脑": "shell:MyComputerFolder",
    "我的电脑": "shell:MyComputerFolder",
    "计算机": "shell:MyComputerFolder",
    "this pc": "shell:MyComputerFolder",
    "my computer": "shell:MyComputerFolder",
    "回收站": "shell:RecycleBinFolder",
    "recycle bin": "shell:RecycleBinFolder",
    "启动文件夹": "shell:Startup",
    "启动目录": "shell:Startup",
    "startup folder": "shell:Startup",
    "appdata": "shell:AppData",
    "应用数据": "shell:AppData",
    "localappdata": "shell:Local AppData",
}

_SETTINGS_URIS: dict[str, str] = {
    "wifi设置": "ms-settings:network-wifi",
    "无线网络": "ms-settings:network-wifi",
    "无线网设置": "ms-settings:network-wifi",
    "wi-fi设置": "ms-settings:network-wifi",
    "wifi": "ms-settings:network-wifi",
    "网络设置": "ms-settings:network-status",
    "网络和internet": "ms-settings:network-status",
    "以太网设置": "ms-settings:network-ethernet",
    "vpn设置": "ms-settings:network-vpn",
    "代理设置": "ms-settings:network-proxy",
    "移动热点": "ms-settings:network-mobilehotspot",
    "热点设置": "ms-settings:network-mobilehotspot",
    "蓝牙设置": "ms-settings:bluetooth",
    "蓝牙": "ms-settings:bluetooth",
    "蓝牙和设备": "ms-settings:bluetooth",
    "bluetooth": "ms-settings:bluetooth",
    "打印机设置": "ms-settings:printers",
    "显示设置": "ms-settings:display",
    "屏幕设置": "ms-settings:display",
    "分辨率设置": "ms-settings:display",
    "屏幕分辨率": "ms-settings:display",
    "屏幕缩放": "ms-settings:display",
    "夜间模式": "ms-settings:nightlight",
    "声音设置": "ms-settings:sound",
    "音频设置": "ms-settings:sound",
    "扬声器设置": "ms-settings:sound",
    "麦克风设置": "ms-settings:privacy-microphone",
    "电源设置": "ms-settings:powersleep",
    "电源和电池": "ms-settings:powersleep",
    "电池设置": "ms-settings:batterysaver",
    "睡眠设置": "ms-settings:powersleep",
    "存储设置": "ms-settings:storagesense",
    "磁盘空间": "ms-settings:storagesense",
    "存储空间": "ms-settings:storagesense",
    "清理磁盘": "ms-settings:storagesense",
    "应用设置": "ms-settings:appsfeatures",
    "应用和功能": "ms-settings:appsfeatures",
    "已安装的应用": "ms-settings:appsfeatures",
    "卸载程序": "ms-settings:appsfeatures",
    "默认应用": "ms-settings:defaultapps",
    "开机启动项": "ms-settings:startupapps",
    "启动应用": "ms-settings:startupapps",
    "系统更新": "ms-settings:windowsupdate",
    "windows更新": "ms-settings:windowsupdate",
    "个性化设置": "ms-settings:personalization",
    "个性化": "ms-settings:personalization",
    "壁纸设置": "ms-settings:personalization-background",
    "主题设置": "ms-settings:themes",
    "颜色设置": "ms-settings:colors",
    "深色模式设置": "ms-settings:colors",
    "任务栏设置": "ms-settings:taskbar",
    "通知设置": "ms-settings:notifications",
    "日期和时间": "ms-settings:dateandtime",
    "时间设置": "ms-settings:dateandtime",
    "语言设置": "ms-settings:regionlanguage",
    "输入法设置": "ms-settings:regionlanguage",
    "隐私设置": "ms-settings:privacy",
    "剪贴板设置": "ms-settings:clipboard",
    "多任务设置": "ms-settings:multitasking",
    "关于电脑": "ms-settings:about",
    "系统信息": "ms-settings:about",
    "电脑配置": "ms-settings:about",
    "远程桌面设置": "ms-settings:remotedesktop",
    "账户设置": "ms-settings:yourinfo",
    "辅助功能": "ms-settings:easeofaccess",
    "游戏模式": "ms-settings:gaming-gamemode",
}

_SYSTEM_TOOLS: dict[str, tuple[str, list[str]]] = {
    "设备管理器": ("cmd", ["mmc.exe", "devmgmt.msc"]),
    "device manager": ("cmd", ["mmc.exe", "devmgmt.msc"]),
    "磁盘管理": ("cmd", ["mmc.exe", "diskmgmt.msc"]),
    "disk management": ("cmd", ["mmc.exe", "diskmgmt.msc"]),
    "服务管理器": ("cmd", ["mmc.exe", "services.msc"]),
    "服务": ("cmd", ["mmc.exe", "services.msc"]),
    "系统服务": ("cmd", ["mmc.exe", "services.msc"]),
    "事件查看器": ("cmd", ["mmc.exe", "eventvwr.msc"]),
    "注册表编辑器": ("cmd", ["regedit.exe"]),
    "注册表": ("cmd", ["regedit.exe"]),
    "环境变量": ("cmd", ["rundll32.exe", "sysdm.cpl,EditEnvironmentVariables"]),
    "系统属性": ("cmd", ["control.exe", "sysdm.cpl"]),
    "程序和功能": ("cmd", ["control.exe", "appwiz.cpl"]),
    "网络连接": ("cmd", ["control.exe", "ncpa.cpl"]),
    "声音控制面板": ("cmd", ["control.exe", "mmsys.cpl"]),
    "电源选项": ("cmd", ["control.exe", "powercfg.cpl"]),
    "资源监视器": ("cmd", ["resmon.exe"]),
    "系统配置": ("cmd", ["msconfig.exe"]),
    "直接诊断": ("cmd", ["dxdiag.exe"]),
}

_APP_ALIASES: dict[str, list[str]] = {
    "剪映": ["JianyingPro.exe"],
    "剪映专业版": ["JianyingPro.exe"],
    "notepad": ["notepad.exe"],
    "记事本": ["notepad.exe"],
    "calculator": ["calc.exe"],
    "calc": ["calc.exe"],
    "计算器": ["calc.exe"],
    "paint": ["mspaint.exe"],
    "画图": ["mspaint.exe"],
    "画板": ["mspaint.exe"],
    "画图工具": ["mspaint.exe"],
    "explorer": ["explorer.exe"],
    "file explorer": ["explorer.exe"],
    "文件资源管理器": ["explorer.exe"],
    "资源管理器": ["explorer.exe"],
    "terminal": ["wt.exe", "powershell.exe", "cmd.exe"],
    "windows terminal": ["wt.exe", "powershell.exe"],
    "终端": ["wt.exe", "powershell.exe", "cmd.exe"],
    "powershell": ["pwsh.exe", "powershell.exe"],
    "word": ["WINWORD.EXE"],
    "excel": ["EXCEL.EXE"],
    "ppt": ["POWERPNT.EXE"],
    "powerpoint": ["POWERPNT.EXE"],
    "wps": ["wps.exe", "ksolaunch.exe"],
    "wps office": ["wps.exe", "ksolaunch.exe"],
    "cmd": ["cmd.exe"],
    "command prompt": ["cmd.exe"],
    "命令行": ["cmd.exe"],
    "命令提示符": ["cmd.exe"],
    "task manager": ["taskmgr.exe"],
    "taskmgr": ["taskmgr.exe"],
    "taskmgr.exe": ["taskmgr.exe"],
    "任务管理器": ["taskmgr.exe"],
    "任务管理": ["taskmgr.exe"],
    "进程管理器": ["taskmgr.exe"],
    "进程管理": ["taskmgr.exe"],
    "process manager": ["taskmgr.exe"],
    "性能监视器": ["perfmon.exe"],
    "perfmon": ["perfmon.exe"],
    "control panel": ["control.exe"],
    "控制面板": ["control.exe"],
    "snipping tool": ["SnippingTool.exe"],
    "截图工具": ["SnippingTool.exe"],
    "browser": ["msedge.exe", "chrome.exe", "firefox.exe"],
    "浏览器": ["msedge.exe", "chrome.exe", "firefox.exe"],
    "edge": ["msedge.exe"],
    "edge浏览器": ["msedge.exe"],
    "microsoft edge": ["msedge.exe"],
    "微软浏览器": ["msedge.exe"],
    "erjie": ["msedge.exe"],
    "erjie浏览器": ["msedge.exe"],
    "鹅捷浏览器": ["msedge.exe"],
    "爱捷浏览器": ["msedge.exe"],
    "爱界浏览器": ["msedge.exe"],
    "艾吉浏览器": ["msedge.exe"],
    "二姐浏览器": ["msedge.exe"],
    "chrome": ["chrome.exe"],
    "chrome浏览器": ["chrome.exe"],
    "google chrome": ["chrome.exe"],
    "谷歌浏览器": ["chrome.exe"],
    "firefox": ["firefox.exe"],
    "firefox浏览器": ["firefox.exe"],
    "火狐": ["firefox.exe"],
    "火狐浏览器": ["firefox.exe"],
    "vscode": ["code.cmd", "Code.exe"],
    "visual studio code": ["code.cmd", "Code.exe"],
    "code": ["code.cmd", "Code.exe"],
    "豆包": ["Doubao.exe"],
    "doubao": ["Doubao.exe"],
    "豆包浏览器": ["DoubaoBrowser.exe"],
    "deepseek": ["DeepSeek Harness.exe"],
    "deepseek harness": ["DeepSeek Harness.exe"],
    "深度求索": ["DeepSeek Harness.exe"],
    "settings": ["ms-settings:"],
    "设置": ["ms-settings:"],
}

_BROWSER_EXES: dict[str, str] = {
    "edge": "msedge.exe",
    "chrome": "chrome.exe",
    "firefox": "firefox.exe",
}

WEBSITE_ALIASES: dict[str, str] = {
    "bilibili": "https://www.bilibili.com",
    "b站": "https://www.bilibili.com",
    "哔哩哔哩": "https://www.bilibili.com",
    "比利比利": "https://www.bilibili.com",
    "github": "https://github.com",
    "baidu": "https://www.baidu.com",
    "百度": "https://www.baidu.com",
    "bing": "https://www.bing.com",
    "必应": "https://www.bing.com",
    "google": "https://www.google.com",
    "谷歌": "https://www.google.com",
    "youtube": "https://www.youtube.com",
    "油管": "https://www.youtube.com",
    "zhihu": "https://www.zhihu.com",
    "知乎": "https://www.zhihu.com",
    "weibo": "https://weibo.com",
    "微博": "https://weibo.com",
    "douyin": "https://www.douyin.com",
    "抖音": "https://www.douyin.com",
    "taobao": "https://www.taobao.com",
    "淘宝": "https://www.taobao.com",
    "jd": "https://www.jd.com",
    "京东": "https://www.jd.com",
    "工具站": "https://veryusefultools.com",
    "实用工具站": "https://veryusefultools.com",
    "veryusefultools": "https://veryusefultools.com",
    "veryusefultools.com": "https://veryusefultools.com",
    "中转站": "https://queqiaozhongzhuan.top",
    "鹊桥中转站": "https://queqiaozhongzhuan.top",
    "鹊桥": "https://queqiaozhongzhuan.top",
    "queqiaozhongzhuan": "https://queqiaozhongzhuan.top",
    "queqiaozhongzhuan.top": "https://queqiaozhongzhuan.top",
}


def resolve_configured_browser() -> str | None:
    """Return the executable path for FREEDIVE_DEFAULT_BROWSER / FREEFALL_DEFAULT_BROWSER."""
    pref = (os.environ.get("FREEDIVE_DEFAULT_BROWSER") or os.environ.get("FREEFALL_DEFAULT_BROWSER") or "auto").strip()
    if not pref or pref.lower() == "auto":
        return None
    exe = _BROWSER_EXES.get(pref.lower())
    if exe:
        return shutil.which(exe) or _find_app_path_registry(exe)
    p = Path(os.path.expandvars(os.path.expanduser(pref.strip('"'))))
    return str(p) if p.is_file() else None


def resolve_local_folder(name: str, *, include_home_children: bool = True) -> str | None:
    """Resolve spoken Chinese/English folder names, drive letters, and nested paths."""
    import re
    cleaned = name.strip().strip('"').strip("'").rstrip("。！! ")
    if not cleaned:
        return None
    low = cleaned.lower()
    compact = "".join(low.split())

    # 1. Special shell folders (This PC, Recycle Bin, Startup, AppData)
    for key in (low, compact):
        if key in _SHELL_FOLDERS:
            return _SHELL_FOLDERS[key]

    # 2. Temp folder & current working directory
    if compact in ("临时文件夹", "临时目录", "temp", "temp文件夹"):
        tmp = os.environ.get("TEMP") or os.environ.get("TMP")
        if tmp and Path(tmp).is_dir():
            return str(Path(tmp))
    if compact in ("当前目录", "当前文件夹", "工作目录"):
        return str(Path.cwd())

    # 3. Spoken drive letters: "C盘", "D盘根目录", "f:", "E:\"
    m_drive = re.fullmatch(r"([a-zA-Z])\s*(?:盘(?:根目录|目录|文件夹)?|:[/\\]?)", cleaned)
    if m_drive:
        drive_path = Path(f"{m_drive.group(1).upper()}:\\")
        if drive_path.exists():
            return str(drive_path)

    # 4. Spoken drive + subpath: "D盘的资料", "F盘下的work", "C盘里的Users"
    m_drive_sub = re.fullmatch(r"([a-zA-Z])\s*盘(?:里|中|下|里面|下面)?的?\s*(.+)", cleaned)
    if m_drive_sub:
        raw_sub = m_drive_sub.group(2).strip()
        sub_name = re.sub(r"(?:文件夹|目录)$", "", raw_sub).strip() or raw_sub
        for cand_sub in (raw_sub, sub_name):
            cand = Path(f"{m_drive_sub.group(1).upper()}:\\") / cand_sub.lstrip("\\/")
            if cand.is_dir():
                return str(cand)

    # 5. Spoken standard parent + child folder: "桌面上的项目", "下载里的安装包", "文档下的报告"
    m_child = re.fullmatch(
        r"(桌面|下载|文档|我的文档|图片|音乐|视频)(?:上|里|中|下|里面|下面)?的?\s*(.+)", cleaned
    )
    if m_child:
        parent_sub = _FOLDERS.get(m_child.group(1), "")
        parent = Path.home() / parent_sub if parent_sub else Path.home()
        raw_child = m_child.group(2).strip()
        stripped_child = re.sub(r"(?:文件夹|目录)$", "", raw_child).strip()
        for child_name in (raw_child, stripped_child):
            if not child_name:
                continue
            cand = parent / child_name
            if cand.is_dir():
                return str(cand)

    # 6. Well-known user folders (exact or compact)
    for key in (low, compact):
        if key in _FOLDERS:
            sub = _FOLDERS[key]
            folder = Path.home() / sub if sub else Path.home()
            if folder.is_dir():
                return str(folder)

    # 7. Explicit existing path (supports env vars, ~, forward/back slashes)
    if any(ch in cleaned for ch in ("\\", "/", ":")) or cleaned.startswith("~"):
        expanded = Path(os.path.expandvars(os.path.expanduser(cleaned)))
        if expanded.is_dir():
            return str(expanded)

    # 8. Direct child folder inside Desktop / Downloads / Documents / Home
    # (Skip `Home` when called before app aliases/shortcuts so app data dirs like
    # `C:\Users\<me>\Doubao` never shadow `open "Doubao"`.)
    if len(cleaned) <= 80 and not any(ch in cleaned for ch in ("<", ">", "|", "*", "?")):
        bases = (
            (Path.home() / "Desktop", Path.home() / "Downloads", Path.home() / "Documents", Path.home())
            if include_home_children
            else (Path.home() / "Desktop", Path.home() / "Downloads", Path.home() / "Documents")
        )
        for base in bases:
            if not base.is_dir():
                continue
            cand = base / cleaned
            if cand.is_dir():
                return str(cand)
    return None


_COMMON_EXE_DIRS = [
    Path(os.environ.get("ProgramFiles", r"C:\Program Files")),
    Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")),
    Path(os.environ.get("LOCALAPPDATA", "")) / "Programs",
]

_START_MENU_DIRS = [
    Path(os.environ.get("APPDATA", "")) / r"Microsoft\Windows\Start Menu\Programs",
    Path(os.environ.get("ProgramData", r"C:\ProgramData")) / r"Microsoft\Windows\Start Menu\Programs",
]


def _find_app_path_registry(exe_name: str) -> str | None:
    if sys.platform != "win32":
        return None
    import winreg

    subkey = rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{exe_name}"
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(hive, subkey) as key:
                val, _ = winreg.QueryValueEx(key, None)
                if val and Path(val).exists():
                    return str(val)
        except OSError:
            continue
    return None


def open_target_key(name: str) -> str:
    """Stable identity for duplicate-open protection (`b站` == its URL)."""
    cleaned = str(name or "").strip().strip('"').strip("'")
    if not cleaned:
        return ""
    low = cleaned.lower()
    compact = "".join(low.split())
    target = WEBSITE_ALIASES.get(low) or WEBSITE_ALIASES.get(compact)
    if target:
        cleaned = target
        low = target.lower()
    if cleaned.lower().startswith(("http://", "https://")):
        try:
            from urllib.parse import urlsplit
            parts = urlsplit(cleaned)
            host = parts.netloc.lower().removeprefix("www.")
            path = parts.path.rstrip("/")
            query = ("?" + parts.query) if parts.query else ""
            return f"url:{host}{path}{query}"
        except Exception:
            return "url:" + low.rstrip("/")
    if low in ("browser", "浏览器"):
        return "browser"
    folder = _FOLDERS.get(low) or _FOLDERS.get(compact)
    if folder is not None:
        return "folder:" + folder.lower()
    return "app:" + compact


def open_site_key(name: str) -> str:
    """Site identity for URL opens (www.bilibili.com and search.bilibili.com match)."""
    key = open_target_key(name)
    if not key.startswith("url:"):
        return ""
    host = key[4:].split("/", 1)[0].split("?", 1)[0].lower()
    parts = host.split(".")
    if len(parts) >= 3 and ".".join(parts[-2:]) in {"com.cn", "com.hk", "com.tw", "co.uk", "com.au"}:
        return "site:" + ".".join(parts[-3:])
    if len(parts) >= 2:
        return "site:" + ".".join(parts[-2:])
    return "site:" + host if host else ""


_APP_SUFFIX_RE = re.compile(r"(?:客户端|桌面版|网页版|软件|程序|应用|工具|窗口)$")


def resolve_target(name: str, *, _allow_phonetic: bool = True) -> tuple[str, str] | None:
    """Resolve `name` to `(kind, target)` where kind is 'uri', 'folder', 'shortcut', or 'exe'."""
    cleaned = name.strip().strip('"').strip("'")
    if not cleaned:
        return None
    low = cleaned.lower()
    compact = "".join(low.split())

    # 0. Web URLs, Windows ms-settings URIs, shell folders & common website aliases
    m_exp = re.match(r"^explorer(?:\.exe)?\s+(.+)$", cleaned, re.I)
    if m_exp:
        arg = m_exp.group(1).strip().strip('"').strip("'")
        if arg.lower().startswith(("shell:", "search-ms:")):
            return ("uri", arg)
        sub_folder = resolve_local_folder(arg)
        if sub_folder:
            return ("uri" if sub_folder.startswith("shell:") else "folder", sub_folder)
    if low.startswith(("http://", "https://", "ms-settings:", "shell:", "search-ms:")):
        return ("uri", cleaned)
    if low in WEBSITE_ALIASES:
        return ("uri", WEBSITE_ALIASES[low])
    if compact in WEBSITE_ALIASES:
        return ("uri", WEBSITE_ALIASES[compact])
    if low in _SETTINGS_URIS:
        return ("uri", _SETTINGS_URIS[low])
    if compact in _SETTINGS_URIS:
        return ("uri", _SETTINGS_URIS[compact])
    if low in _SYSTEM_TOOLS:
        return ("tool", low)
    if compact in _SYSTEM_TOOLS:
        return ("tool", compact)
    if low in ("browser", "浏览器"):
        pref_exe = resolve_configured_browser()
        if pref_exe:
            return ("exe", pref_exe)

    # 1. Explicit existing path (file or directory)
    expanded = Path(os.path.expandvars(os.path.expanduser(cleaned)))
    if expanded.exists():
        return ("folder" if expanded.is_dir() else "exe", str(expanded))

    # 2. Local folders, drives, shell locations, and Desktop/Downloads/Documents subfolders
    # Defer bare `Path.home()/<name>` child directories (and folders matching known app aliases
    # such as `Documents/wps`) until AFTER app aliases & shortcuts so data folders never shadow apps.
    if low not in _APP_ALIASES and compact not in _APP_ALIASES:
        folder = resolve_local_folder(cleaned, include_home_children=False)
        if folder:
            return ("uri" if folder.startswith("shell:") else "folder", folder)

    # 3. Known Windows app aliases
    candidates = list(_APP_ALIASES.get(low, []) or _APP_ALIASES.get(compact, []))
    if not candidates:
        candidates = [cleaned if low.endswith(".exe") else f"{cleaned}.exe"]

    for cand in candidates:
        if cand.endswith(":"):
            return ("uri", cand)
        found = shutil.which(cand)
        if found:
            return ("exe", found)
        reg = _find_app_path_registry(cand)
        if reg:
            return ("exe", reg)

    # 4. Start Menu shortcut (.lnk)
    if low in ("剪映", "剪映专业版"):
        for root in _START_MENU_DIRS:
            if root.is_dir():
                for lnk in root.rglob("剪映专业版.lnk"):
                    return ("shortcut", str(lnk))
        return None

    # The index covers the Start Menu and Desktop, without substring launches.
    if sys.platform == "win32":
        try:
            from ..winapp.app_index import get_app_index
            idx = get_app_index()
            probe_names = [cleaned]
            # Cross-language alias lookup via shared executable name in _APP_ALIASES
            # (e.g. "Doubao" -> shares "doubao.exe" with "豆包" -> finds "豆包.lnk").
            cand_low = {c.lower() for c in candidates if c.lower().endswith(".exe")}
            if cand_low:
                for ak, av in _APP_ALIASES.items():
                    if ak != low and any(e.lower() in cand_low for e in av):
                        probe_names.append(ak)
            for probe in probe_names:
                matched = idx.resolve(probe)
                # Only an installed name or an explicitly configured alias may
                # launch. A similarity match is a suggestion for unresolved_hint.
                if (matched is not None and not matched.ambiguous
                        and matched.kind in ("exact", "alias")):
                    return ("shortcut", matched.target)
        except Exception:
            pass

    # 4b. Only fall back to bare `Path.home()/<name>` child folders or deferred local folders when no app/shortcut matched.
    if low in _APP_ALIASES or compact in _APP_ALIASES:
        folder = resolve_local_folder(cleaned, include_home_children=False)
        if folder:
            return ("uri" if folder.startswith("shell:") else "folder", folder)
    home_folder = Path.home() / cleaned
    if (
        len(cleaned) <= 80
        and not any(ch in cleaned for ch in ("<", ">", "|", "*", "?", "\\", "/", ":"))
        and home_folder.is_dir()
    ):
        return ("folder", str(home_folder))

    # 5. Strip trailing generic suffixes (e.g. "微信客户端", "任务管理器窗口") and retry once.
    if _allow_phonetic:
        stripped = _APP_SUFFIX_RE.sub("", cleaned).strip()
        if stripped and stripped != cleaned:
            res = resolve_target(stripped, _allow_phonetic=False)
            if res is not None:
                return res
        # 6. High-precision Chinese phonetic match against canonical Windows aliases/tools/settings.
        try:
            from ..audio.voice_commands import correct_app_name
            repaired = correct_app_name(cleaned)
            if repaired and repaired != cleaned:
                res = resolve_target(repaired, _allow_phonetic=False)
                if res is not None:
                    return res
        except Exception:
            pass

    return None


def unresolved_hint(name: str) -> str:
    """Return a clarification for close matches; the caller must not open it."""
    if sys.platform == "win32":
        try:
            from ..winapp.app_index import get_app_index
            matched = get_app_index().resolve(name)
        except Exception:
            matched = None
        if matched is not None:
            if matched.ambiguous:
                return "找到多个相近应用，请确认名称后重说。"
            if matched.kind != "exact":
                return f"可能是指「{matched.name}」，请说完整名称后再试。"
    try:
        from ..audio.voice_commands import suggest_app_names
        cands = suggest_app_names(name, limit=3)
        if cands:
            return f"未找到「{name}」，相近应用：{'、'.join(cands)}。"
    except Exception:
        pass
    return ""


_prepared = {}
_prepared_lock = threading.Lock()


def prepare_app(name: str) -> None:
    """Resolve only known local aliases. Never open or focus from a partial transcript."""
    key = name.strip().casefold()
    if key not in _APP_ALIASES:
        return
    result = resolve_target(key)
    if result and result[0] == "exe" and Path(result[1]).is_absolute() and Path(result[1]).is_file():
        with _prepared_lock:
            _prepared[key] = (time.monotonic(), result)


def _take_prepared(name: str):
    with _prepared_lock:
        hit = _prepared.pop(name.strip().casefold(), None)
    if hit and 0 <= time.monotonic() - hit[0] <= 3 and Path(hit[1][1]).is_file():
        return hit[1]
    return None


_PROCESS_ALIASES: dict[str, tuple[str, ...]] = {
    "calc.exe": ("calc.exe", "calculatorapp.exe", "calculator.exe"),
    "mspaint.exe": ("mspaint.exe",),
    "notepad.exe": ("notepad.exe",),
    "powershell.exe": ("powershell.exe", "windowsterminal.exe"),
    "cmd.exe": ("cmd.exe", "windowsterminal.exe"),
    "wt.exe": ("windowsterminal.exe", "wt.exe"),
    "msedge.exe": ("msedge.exe",),
    "chrome.exe": ("chrome.exe",),
    "code.exe": ("code.exe",),
    "code.cmd": ("code.exe",),
    "taskmgr.exe": ("taskmgr.exe",),
    "explorer.exe": ("explorer.exe",),
    "wechat.exe": ("wechat.exe", "weixin.exe"),
    "weixin.exe": ("weixin.exe", "wechat.exe"),
    "qq.exe": ("qq.exe",),
    "winword.exe": ("winword.exe",),
    "excel.exe": ("excel.exe",),
    "powerpnt.exe": ("powerpnt.exe",),
    "wps.exe": ("wps.exe", "kprometheus.exe"),
}


def _find_visible_exe_hwnds(exe_path: str) -> list[int]:
    """Return real, visible, non-cloaked window HWNDs belonging to `exe_path`."""
    if sys.platform != "win32":
        return []
    import ctypes
    from ctypes import wintypes

    target_name = Path(exe_path).name.lower()
    accepted = _PROCESS_ALIASES.get(target_name, (target_name,))
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    try:
        dwmapi = ctypes.windll.dwmapi
    except (AttributeError, OSError):
        dwmapi = None
    found_hwnd: list[int] = []
    WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def enum_cb(hwnd, _lparam):
        if not user32.IsWindowVisible(hwnd) or user32.GetWindowTextLengthW(hwnd) == 0:
            return True
        if dwmapi is not None:
            cloaked = wintypes.DWORD()
            hr = dwmapi.DwmGetWindowAttribute(hwnd, 14, ctypes.byref(cloaked), ctypes.sizeof(cloaked))
            if hr == 0 and cloaked.value:
                return True
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if not pid.value:
            return True
        hproc = kernel32.OpenProcess(0x1000, False, pid.value)
        if not hproc:
            return True
        try:
            buf = ctypes.create_unicode_buffer(512)
            size = wintypes.DWORD(len(buf))
            if kernel32.QueryFullProcessImageNameW(hproc, 0, buf, ctypes.byref(size)):
                pname = Path(buf.value).name.lower()
                if pname in accepted:
                    if pname == "explorer.exe":
                        cbuf = ctypes.create_unicode_buffer(64)
                        user32.GetClassNameW(hwnd, cbuf, 64)
                        if cbuf.value not in ("CabinetWClass", "ExploreWClass"):
                            return True
                    found_hwnd.append(int(hwnd))
                    return True
                if pname == "applicationframehost.exe" and target_name == "calc.exe":
                    tbuf = ctypes.create_unicode_buffer(128)
                    user32.GetWindowTextW(hwnd, tbuf, 128)
                    title = tbuf.value.strip().lower()
                    if "计算器" in title or "calculator" in title:
                        found_hwnd.append(int(hwnd))
                        return True
        finally:
            kernel32.CloseHandle(hproc)
        return True

    user32.EnumWindows(WNDENUMPROC(enum_cb), 0)
    return found_hwnd


def _focus_existing_exe(exe_path: str) -> bool:
    """Focus a real, visible window; never accept a cloaked packaged-app shell."""
    if sys.platform != "win32":
        return False
    import ctypes
    from ctypes import wintypes

    target_name = Path(exe_path).name.lower()
    accepted = _PROCESS_ALIASES.get(target_name, (target_name,))
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    try:
        dwmapi = ctypes.windll.dwmapi
    except (AttributeError, OSError):
        dwmapi = None
    found_hwnd: list[int] = []

    WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def enum_cb(hwnd, _lparam):
        if not user32.IsWindowVisible(hwnd) or user32.GetWindowTextLengthW(hwnd) == 0:
            return True
        # Packaged apps can leave a hidden, cloaked internal window with a
        # title while the real frame is minimized/hidden. It is not a launch
        # target: focusing it reports success while nothing appears on screen.
        if dwmapi is not None:
            cloaked = wintypes.DWORD()
            hr = dwmapi.DwmGetWindowAttribute(hwnd, 14, ctypes.byref(cloaked), ctypes.sizeof(cloaked))
            if hr == 0 and cloaked.value:
                return True
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if not pid.value:
            return True
        hproc = kernel32.OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not hproc:
            return True
        try:
            buf = ctypes.create_unicode_buffer(512)
            size = wintypes.DWORD(len(buf))
            if kernel32.QueryFullProcessImageNameW(hproc, 0, buf, ctypes.byref(size)):
                pname = Path(buf.value).name.lower()
                if pname in accepted:
                    if pname == "explorer.exe":
                        cbuf = ctypes.create_unicode_buffer(64)
                        user32.GetClassNameW(hwnd, cbuf, 64)
                        if cbuf.value not in ("CabinetWClass", "ExploreWClass"):
                            return True
                    found_hwnd.append(int(hwnd))
                    return True
                # UWP windows hosted by ApplicationFrameHost.exe (e.g., Windows 11 Calculator)
                if pname == "applicationframehost.exe" and target_name == "calc.exe":
                    tbuf = ctypes.create_unicode_buffer(128)
                    user32.GetWindowTextW(hwnd, tbuf, 128)
                    title = tbuf.value.strip().lower()
                    if "计算器" in title or "calculator" in title:
                        found_hwnd.append(int(hwnd))
                        return True
        finally:
            kernel32.CloseHandle(hproc)
        return True

    # Fast path: target executable is already the visible foreground window.
    fg_now = user32.GetForegroundWindow()
    if fg_now and not user32.IsIconic(fg_now) and user32.IsWindowVisible(fg_now):
        pid_now = wintypes.DWORD()
        user32.GetWindowThreadProcessId(fg_now, ctypes.byref(pid_now))
        if pid_now.value:
            h_now = kernel32.OpenProcess(0x1000, False, pid_now.value)
            if h_now:
                try:
                    buf_now = ctypes.create_unicode_buffer(512)
                    sz_now = wintypes.DWORD(len(buf_now))
                    if kernel32.QueryFullProcessImageNameW(h_now, 0, buf_now, ctypes.byref(sz_now)):
                        pn_now = Path(buf_now.value).name.lower()
                        if pn_now in accepted:
                            if pn_now == "explorer.exe":
                                cb_now = ctypes.create_unicode_buffer(64)
                                user32.GetClassNameW(fg_now, cb_now, 64)
                                if cb_now.value in ("CabinetWClass", "ExploreWClass"):
                                    return True
                            else:
                                return True
                        if pn_now == "applicationframehost.exe" and target_name == "calc.exe":
                            tb_now = ctypes.create_unicode_buffer(128)
                            user32.GetWindowTextW(fg_now, tb_now, 128)
                            tl_now = tb_now.value.strip().lower()
                            if "计算器" in tl_now or "calculator" in tl_now:
                                return True
                finally:
                    kernel32.CloseHandle(h_now)
    user32.EnumWindows(WNDENUMPROC(enum_cb), 0)
    if not found_hwnd:
        return False
    # Prefer non-minimized real windows before minimized ones.
    found_hwnd.sort(key=lambda h: bool(user32.IsIconic(h)))
    for hwnd in found_hwnd:
        # Prefer the non-minimized window if the packaged and legacy frames
        # are both present. Restore only a real window, never a cloaked child.
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, 9)  # SW_RESTORE
            for _ in range(12):
                time.sleep(0.05)
                if not user32.IsIconic(hwnd):
                    break
            if user32.IsIconic(hwnd):
                continue
        cur_tid = kernel32.GetCurrentThreadId()
        fg_hwnd = user32.GetForegroundWindow()
        attached: list[int] = []
        for h_ref in (fg_hwnd, hwnd):
            if not h_ref:
                continue
            tid = user32.GetWindowThreadProcessId(h_ref, None)
            if tid and tid != cur_tid and tid not in attached:
                if user32.AttachThreadInput(cur_tid, tid, True):
                    attached.append(tid)
        try:
            user32.BringWindowToTop(hwnd)
            user32.SetForegroundWindow(hwnd)
            if user32.GetForegroundWindow() != hwnd and hasattr(user32, "SwitchToThisWindow"):
                user32.SwitchToThisWindow(hwnd, True)
        finally:
            for tid in attached:
                user32.AttachThreadInput(cur_tid, tid, False)
        # Native restore/focus is asynchronous. Only report success when the
        # real window is visible and owns the foreground. A later key must
        # never go to the previously active application.
        for _ in range(12):
            rect = wintypes.RECT()
            visible = bool(user32.IsWindowVisible(hwnd)) and not bool(user32.IsIconic(hwnd))
            if visible and user32.GetWindowRect(hwnd, ctypes.byref(rect)):
                on_screen = rect.bottom > rect.top + 100 and rect.right > rect.left + 100
                if on_screen and user32.GetForegroundWindow() == hwnd:
                    return True
            time.sleep(0.05)
    return False


def _focus_existing_window_by_name(name: str) -> bool:
    """Focus an already-open non-browser desktop window matching `name` (by exe stem or title)."""
    if sys.platform != "win32":
        return False
    import ctypes
    from ctypes import wintypes

    low = (name or "").strip().lower()
    if not low or len(low) < 2:
        return False
    aliases = {low}
    for exe in _APP_ALIASES.get(low, ()):
        aliases.add(Path(exe).stem.lower())
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    try:
        dwmapi = ctypes.windll.dwmapi
    except (AttributeError, OSError):
        dwmapi = None
    skip_exes = {"msedge.exe", "chrome.exe", "firefox.exe", "brave.exe", "explorer.exe", "antigravity.exe"}
    own_pid = os.getpid()
    found: list[int] = []
    WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def _cb(hwnd, _lp):
        if not user32.IsWindowVisible(hwnd) or user32.GetWindowTextLengthW(hwnd) == 0:
            return True
        if dwmapi is not None:
            cloaked = wintypes.DWORD()
            if dwmapi.DwmGetWindowAttribute(hwnd, 14, ctypes.byref(cloaked), ctypes.sizeof(cloaked)) == 0 and cloaked.value:
                return True
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if not pid.value or int(pid.value) == own_pid:
            return True
        hp = kernel32.OpenProcess(0x1000, False, pid.value)
        pname = ""
        if hp:
            try:
                buf = ctypes.create_unicode_buffer(512)
                sz = wintypes.DWORD(len(buf))
                if kernel32.QueryFullProcessImageNameW(hp, 0, buf, ctypes.byref(sz)):
                    pname = Path(buf.value).name.lower()
            finally:
                kernel32.CloseHandle(hp)
        if pname in skip_exes and not any(a in pname for a in aliases):
            return True
        tbuf = ctypes.create_unicode_buffer(256)
        user32.GetWindowTextW(hwnd, tbuf, 256)
        title = tbuf.value.strip().lower()
        stem = Path(pname).stem.lower() if pname else ""
        if any(a == stem or (len(a) >= 2 and a in title) for a in aliases):
            found.append(int(hwnd))
        return True

    user32.EnumWindows(WNDENUMPROC(_cb), 0)
    if not found:
        return False
    found.sort(key=lambda h: bool(user32.IsIconic(h)))
    for hwnd in found:
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, 9)
            time.sleep(0.08)
        cur_tid = kernel32.GetCurrentThreadId()
        fg = user32.GetForegroundWindow()
        attached: list[int] = []
        for h_ref in (fg, hwnd):
            if not h_ref:
                continue
            tid = user32.GetWindowThreadProcessId(h_ref, None)
            if tid and tid != cur_tid and tid not in attached:
                if user32.AttachThreadInput(cur_tid, tid, True):
                    attached.append(tid)
        try:
            user32.BringWindowToTop(hwnd)
            user32.SetForegroundWindow(hwnd)
            if user32.GetForegroundWindow() != hwnd and hasattr(user32, "SwitchToThisWindow"):
                user32.SwitchToThisWindow(hwnd, True)
        finally:
            for tid in attached:
                user32.AttachThreadInput(cur_tid, tid, False)
        if user32.GetForegroundWindow() == hwnd:
            return True
    return False


def open_target(name: str, *, dry_run: bool = False) -> tuple[bool, str]:
    """Open a Windows application or folder. Returns (ok, message)."""
    resolved = _take_prepared(name) or resolve_target(name)
    if resolved is None:
        hint = unresolved_hint(name)
        return False, hint or f"Cannot find Windows app or folder: {name!r}"
    kind, target = resolved
    if dry_run:
        return True, f"Would open {kind}: {target}"
    if sys.platform != "win32":
        return False, "win_open only runs on Windows"
    try:
        if kind == "uri" and target.lower().startswith(("http://", "https://")):
            browser_exe = resolve_configured_browser()
            if browser_exe:
                subprocess.Popen([browser_exe, target], close_fds=True)
                return True, f"Opened {target} in {Path(browser_exe).name}"
            os.startfile(target)  # type: ignore[attr-defined]
            return True, f"Opened {target}"
        if kind == "tool":
            _, argv = _SYSTEM_TOOLS[target]
            subprocess.Popen(argv, close_fds=True)
            return True, f"Opened tool {target}"
        if kind == "folder":
            os.startfile(target)  # type: ignore[attr-defined]
            return True, f"Opened folder {target}"
        if kind == "shortcut":
            if _focus_existing_window_by_name(name) or _focus_existing_window_by_name(Path(target).stem):
                return True, f"Focused existing window for {name}"
            os.startfile(target)  # type: ignore[attr-defined]
            deadline = time.monotonic() + 2.5
            while time.monotonic() < deadline:
                time.sleep(0.08)
                if _focus_existing_window_by_name(name) or _focus_existing_window_by_name(Path(target).stem):
                    return True, f"Opened and focused {target}"
            return True, f"Opened {target}"
        if kind == "uri":
            os.startfile(target)  # type: ignore[attr-defined]
            return True, f"Opened {target}"
        if _focus_existing_exe(target):
            return True, f"Focused existing {target}"
        launch_target = target
        if Path(target).name.lower() == "code.cmd":
            sibling = Path(target).parent.parent / "Code.exe"
            if sibling.is_file():
                launch_target = str(sibling)
        elevated_launch = False
        try:
            popen_kwargs: dict[str, object] = {"close_fds": True}
            if sys.platform == "win32" and Path(launch_target).name.lower() in {
                "powershell.exe",
                "pwsh.exe",
                "cmd.exe",
            }:
                # Never inherit a parent console/hidden stdout; always open a visible terminal window.
                popen_kwargs["creationflags"] = subprocess.CREATE_NEW_CONSOLE
            subprocess.Popen([launch_target], **popen_kwargs)  # type: ignore[arg-type]
        except OSError as exc:
            if getattr(exc, "winerror", None) == 740:
                os.startfile(launch_target)  # type: ignore[attr-defined]
                elevated_launch = True
            else:
                raise
        # Wait until the new window is visible. A process starting is not
        # proof the calculator is ready: typed keys could hit the old window.
        deadline = time.monotonic() + 2.8
        settle_s = 0.25 if Path(target).name.lower() == "calc.exe" else 0.12
        while True:
            try:
                if time.monotonic() >= deadline:
                    break
            except StopIteration:
                break
            time.sleep(0.05)
            if _focus_existing_exe(target):
                time.sleep(settle_s)
                return True, f"Opened and focused {target}"
        # UWP activation may hand off to another process; on Windows,
        # report only when the requested app is genuinely present.
        if _focus_existing_exe(target):
            time.sleep(settle_s)
            return True, f"Opened and focused {target}"
        if elevated_launch:
            return True, f"Opened elevated {target}"
        if _find_visible_exe_hwnds(target):
            from .bg_uia import is_foreground_elevated_mismatch

            if is_foreground_elevated_mismatch():
                return False, f"{name} 窗口已打开，但当前前台窗口以管理员权限运行，系统阻止自动切换焦点；未发送后续输入，请手动切换到 {name} 后重试。"
            return False, f"{name} 窗口已打开，但未能切到前台；未发送后续输入，请手动切换到 {name} 后重试。"
        return False, f"{name} 窗口未出现，未发送后续输入或按键。请手动打开后重试。"
    except Exception as exc:
        return False, f"Failed to open {name!r}: {exc}"
