"""界面主题与样式表（米白 / 夜晚深色 / 水彩晴蓝三套主题）。

沿用「开心的工具箱」的配色令牌与 QSS 语言（浅底卡片 + 极淡边框 + 金色强调），
只保留摆符助手实际用到的控件样式：主窗口、设置对话框、页头卡片、4×5 格子按钮、
数值输入框、分组框与常用按钮。
"""
from __future__ import annotations

from typing import Dict

from paths import assets_dir

_THEMES: Dict[str, Dict[str, str]] = {
    "light": {
        "bg": "#f6f2e9", "sidebar": "#efe9dc", "border": "#ddd5c4",
        "text": "#3b3a36", "muted": "#8a857c", "input_bg": "#fffdf8",
        "input_border": "#d8d0bf", "hover": "#e5ddcb", "btn_bg": "#fbf8f1",
        "btn_border": "#d8d0bf", "title": "#6b5424", "canvas_bg": "#f7f3ec",
        "gold": "#b8934d", "gold_hover": "#caa15c",
        "sel_bg": "#3a3427", "sel_text": "#e8c47c",
        "card": "#fbf8f1", "card_border": "#e8e0d1",
        "danger": "#b4453c", "danger_border": "#e2c8c3", "danger_bg": "#f9eeec",
        "accent_purple": "#6d28d9",
        "accent_blue": "#1f6fb2",
        "chk_off": "check_off.svg", "chk_on": "check_on.svg",
        "combo_arrow": "combo_down.svg",
        "hero_top": "#f9dc90", "hero_bottom": "#dfa63c",
        "hero_hi_top": "#ffeaa8", "hero_hi_bottom": "#ecb84c",
        "hero_edge": "#c08a2a", "hero_text": "#2a2110",
        "warn": "#b26a00", "ok": "#2f7d32",
    },
    "dark": {
        "bg": "#17191d", "sidebar": "#1d2025", "border": "#2a2e35",
        "text": "#c9cdd3", "muted": "#8a919c", "input_bg": "#23262c",
        "input_border": "#2f343c", "hover": "#31373f", "btn_bg": "#262a30",
        "btn_border": "#2f353d", "title": "#f0e6d2", "canvas_bg": "#111111",
        "gold": "#b8934d", "gold_hover": "#caa15c",
        "sel_bg": "#3a3427", "sel_text": "#e8c47c",
        "card": "#1c1f24", "card_border": "#2b3037",
        "danger": "#e0766c", "danger_border": "#4a3330", "danger_bg": "#2a2020",
        "accent_purple": "#a78bfa",
        "accent_blue": "#7ab8f0",
        "chk_off": "check_off_dark.svg", "chk_on": "check_on_dark.svg",
        "combo_arrow": "combo_down_dark.svg",
        "hero_top": "#f7d485", "hero_bottom": "#dda23a",
        "hero_hi_top": "#ffe6a0", "hero_hi_bottom": "#eeb44a",
        "hero_edge": "#e0b55e", "hero_text": "#1c1608",
        "warn": "#e8b661", "ok": "#6fbf73",
    },
    "azure": {
        "bg": "#f1f3fb", "sidebar": "#e6edf9", "border": "#c3d3e8",
        "text": "#3a3f52", "muted": "#7d8ba3", "input_bg": "#fdfdff",
        "input_border": "#c9d7ea", "hover": "#dfe9f7", "btn_bg": "#f6f9fe",
        "btn_border": "#cbd9ec", "title": "#2f4a6d", "canvas_bg": "#eef4fb",
        "gold": "#b79750", "gold_hover": "#c8a967",
        "sel_bg": "#d6e2f6", "sel_text": "#2b4c74",
        "card": "#faf9fe", "card_border": "#dfdcf2",
        "danger": "#b4443c", "danger_border": "#ecd0cc", "danger_bg": "#fdf0ee",
        "accent_purple": "#6d4bc0",
        "accent_blue": "#1f6fb2",
        "chk_off": "check_off.svg", "chk_on": "check_on.svg",
        "combo_arrow": "combo_down.svg",
        "hero_top": "#fbeec6", "hero_bottom": "#e8c88a",
        "hero_hi_top": "#fff8e0", "hero_hi_bottom": "#f2d9a2",
        "hero_edge": "#d3ad6e", "hero_text": "#4a3a1c",
        "warn": "#a86400", "ok": "#2b7a4b",
        "bg_gradient": (
            "qlineargradient(x1:0, y1:0, x2:0.15, y2:1,"
            " stop:0 #d3e4f8, stop:0.42 #e9f0fb, stop:0.78 #f7f2fa, stop:1 #fdeff4)"
        ),
        "sidebar_gradient": (
            "qlineargradient(x1:0, y1:0, x2:1, y2:1,"
            " stop:0 #dae6f8, stop:1 #f0edfa)"
        ),
    },
}


def theme_names():
    return list(_THEMES.keys())


def normalize_theme(mode: str) -> str:
    mode = str(mode or "")
    return mode if mode in _THEMES else "light"


def qss(mode: str) -> str:
    t = _THEMES[normalize_theme(mode)]
    _chk = assets_dir().as_posix()
    _bg = t.get("bg_gradient") or t["bg"]
    return f"""
QMainWindow, QWidget#root {{ background:{_bg}; }}
QDialog#settingsDialog {{ background:{_bg}; }}
QTabWidget#settingsTabs::pane {{ border:1px solid {t['card_border']};
    border-radius:10px; background:{t['card']}; top:-1px; }}
QTabWidget#settingsTabs QTabBar::tab {{ background:transparent; color:{t['muted']};
    font:12px 'Microsoft YaHei'; padding:7px 18px; margin-right:4px;
    border:1px solid transparent; border-top-left-radius:8px;
    border-top-right-radius:8px; }}
QTabWidget#settingsTabs QTabBar::tab:hover {{ color:{t['text']}; background:{t['hover']}; }}
QTabWidget#settingsTabs QTabBar::tab:selected {{ color:{t['gold']}; background:{t['card']};
    border:1px solid {t['card_border']}; border-bottom-color:{t['card']};
    font-weight:bold; }}
QLabel#appTitle {{ color:{t['title']}; font:bold 18px 'Microsoft YaHei'; }}
QLabel#pageTitle {{ color:{t['title']}; font:bold 17px 'Microsoft YaHei'; }}
QLabel#subtitle {{ color:{t['muted']}; font:12px 'Microsoft YaHei'; }}
QLabel#hint {{ color:{t['muted']}; font:11px 'Microsoft YaHei'; }}
QLabel {{ color:{t['text']}; }}
QCheckBox {{ color:{t['text']}; font:12px 'Microsoft YaHei'; spacing:7px; }}
QCheckBox::indicator {{ width:16px; height:16px; }}
QCheckBox::indicator:unchecked {{ image:url("{_chk}/{t['chk_off']}"); }}
QCheckBox::indicator:checked {{ image:url("{_chk}/{t['chk_on']}"); }}
QCheckBox:disabled {{ color:{t['muted']}; }}
QGroupBox {{ background:{t['card']}; border:1px solid {t['card_border']};
    border-radius:10px; margin-top:16px; padding:4px 14px 12px;
    color:{t['title']}; font:12px 'Microsoft YaHei'; }}
QGroupBox::title {{ subcontrol-origin:margin; subcontrol-position:top left;
    left:14px; top:7px; padding:0 7px; background:{t['card']};
    color:{t['title']}; font:bold 13px 'Microsoft YaHei'; }}
QFrame#heroCard {{
    background:{t['card']}; border:1px solid {t['card_border']};
    border-radius:14px;
}}
QFrame#heroCard QLabel {{ background:transparent; }}
QPushButton#primary {{ background:{t['gold']}; color:#20232a; font:bold 13px 'Microsoft YaHei';
    border:none; border-radius:4px; padding:6px 16px; text-align:center; }}
QPushButton#primary:hover {{ background:{t['gold_hover']}; }}
QPushButton#plain {{ background:{t['btn_bg']}; color:{t['text']}; border:1px solid {t['btn_border']};
    border-radius:6px; padding:6px 14px; font:12px 'Microsoft YaHei'; }}
QPushButton#plain:hover {{ background:{t['hover']}; border-color:{t['gold_hover']}; }}
QPushButton#plain:pressed {{ background:{t['gold']}; color:#20232a; }}
QPushButton#plain:disabled {{ color:{t['muted']}; border-color:{t['btn_border']};
    background:transparent; }}
QPushButton#danger {{ background:{t['btn_bg']}; color:{t['danger']};
    border:1px solid {t['danger_border']}; border-radius:6px;
    padding:5px 18px; font:bold 12px 'Microsoft YaHei'; }}
QPushButton#danger:hover {{ background:{t['danger_bg']}; border-color:{t['danger']}; }}
QPushButton#danger:pressed {{ background:{t['danger']}; color:#fffdf8; }}
QPushButton#danger:disabled {{ background:transparent; color:{t['muted']};
    border:1px solid {t['btn_border']}; font-weight:normal; }}
QPushButton#slotBtn {{ background:{t['input_bg']}; color:{t['text']};
    border:1px solid {t['btn_border']}; border-radius:9px;
    font:13px 'Microsoft YaHei'; padding:7px 8px; text-align:center; }}
QPushButton#slotBtn:hover {{ background:{t['hover']}; border-color:{t['gold']}; }}
QPushButton#slotBtn:pressed {{ background:{t['gold']}; color:#20232a; border-color:{t['gold']}; }}
QPushButton#slotBtn:disabled {{ background:transparent; color:{t['muted']};
    border:1px dashed {t['input_border']}; }}
QPushButton#slotBtn[recording="true"] {{ background:{t['gold']}; color:#20232a;
    border:1px solid {t['gold']}; font-weight:bold; }}
QPushButton#slotBtn[hint="true"] {{ background:{t['hover']}; color:{t['text']};
    border:2px solid {t['gold']}; font-weight:bold; }}
QPushButton#slotBtn[hint="true"]:hover {{ border:2px solid {t['gold']}; }}
QSpinBox {{ background:{t['input_bg']}; color:{t['text']};
    border:1px solid {t['input_border']}; border-radius:6px;
    padding:3px 4px 3px 8px; font:12px 'Microsoft YaHei'; }}
QSpinBox:focus {{ border-color:{t['gold']}; }}
QSpinBox:disabled {{ color:{t['muted']}; }}
QSpinBox QLineEdit {{ background:transparent; border:none; padding:0;
    font:12px 'Microsoft YaHei'; color:{t['text']};
    selection-background-color:#3d5a80; selection-color:#fffdf8; }}
QSpinBox::up-button {{ subcontrol-origin:border; subcontrol-position:top right;
    width:17px; border:none; border-left:1px solid {t['input_border']};
    border-top-right-radius:6px; background:transparent; }}
QSpinBox::down-button {{ subcontrol-origin:border; subcontrol-position:bottom right;
    width:17px; border:none; border-left:1px solid {t['input_border']};
    border-bottom-right-radius:6px; background:transparent; }}
QSpinBox::up-button:hover, QSpinBox::down-button:hover {{ background:{t['hover']}; }}
QSpinBox::up-arrow {{ image:url("{_chk}/spin_up.svg"); width:7px; height:7px; }}
QSpinBox::down-arrow {{ image:url("{_chk}/spin_down.svg"); width:7px; height:7px; }}
QLineEdit {{ background:{t['input_bg']}; color:{t['text']}; border:1px solid {t['input_border']};
    border-radius:4px; padding:5px 8px; font:12px 'Microsoft YaHei';
    selection-background-color:#3d5a80; }}
QLineEdit:focus {{ border-color:{t['gold']}; }}
QLineEdit:disabled {{ color:{t['muted']}; }}
QComboBox {{ background:{t['input_bg']}; color:{t['text']};
    border:1px solid {t['input_border']}; border-radius:6px;
    padding:4px 22px 4px 8px; font:12px 'Microsoft YaHei'; }}
QComboBox::drop-down {{ subcontrol-origin:padding; subcontrol-position:center right;
    width:20px; border:none; background:transparent; }}
QComboBox::down-arrow {{ image:url("{_chk}/{t['combo_arrow']}");
    width:10px; height:10px; }}
QComboBox:focus, QComboBox:hover {{ border-color:{t['gold']}; }}
QComboBox QAbstractItemView {{ background:{t['input_bg']}; color:{t['text']};
    border:1px solid {t['border']}; outline:none;
    selection-background-color:{t['hover']}; selection-color:{t['text']}; }}
QListWidget {{ background:{t['input_bg']}; color:{t['text']};
    border:1px solid {t['input_border']}; border-radius:6px;
    font:12px 'Microsoft YaHei'; outline:none; }}
QListWidget::item {{ padding:6px 6px; }}
QListWidget::item:selected {{ background:{t['hover']}; color:{t['title']}; }}
QPushButton#primary {{
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
        stop:0 {t['hero_hi_top']}, stop:0.52 {t['hero_top']}, stop:1 {t['hero_bottom']});
    color:{t['hero_text']}; border:1px solid {t['hero_edge']};
    border-top:1px solid {t['hero_hi_top']};
    border-radius:12px; padding:7px 18px;
    font:bold 13px 'Microsoft YaHei'; text-align:center;
}}
QPushButton#primary:hover {{
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
        stop:0 {t['hero_hi_top']}, stop:0.5 {t['hero_hi_top']}, stop:1 {t['hero_hi_bottom']});
    border-color:{t['gold_hover']};
}}
QPushButton#primary:pressed {{
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
        stop:0 {t['hero_bottom']}, stop:1 {t['hero_top']});
    border-top:1px solid {t['hero_edge']};
}}
QPushButton#primary:disabled {{
    background:{t['btn_bg']}; color:{t['muted']}; border:1px solid {t['input_border']};
}}
QToolTip {{ background:{t['card']}; color:{t['text']}; border:1px solid {t['border']};
    padding:4px 6px; font:12px 'Microsoft YaHei'; }}
QScrollArea {{ border:none; background:transparent; }}
QScrollArea > QWidget > QWidget {{ background:transparent; }}
"""
