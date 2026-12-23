"""原生 Qt 轻量样式：浅色表面、清晰字段与天依蓝主动作。"""

SCROLLBAR_STYLE = """
    QScrollBar:vertical { background: transparent; width: 10px; margin: 0; }
    QScrollBar::handle:vertical { background: #B8CBD6; min-height: 24px; border-radius: 5px; }
    QScrollBar::handle:vertical:hover { background: #7DA9BF; }
    QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
    QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: none; }
"""

DIALOG_STYLE = """
    QDialog { background: #F2F8FC; }
    QLabel, QCheckBox { color: #1F3340; }
    QCheckBox { font-size: 14px; spacing: 8px; }
    QCheckBox:disabled { color: #6D7F8A; }
    QLineEdit, QTextEdit, QPlainTextEdit, QComboBox {
        background: #FFFFFF;
        color: #1F3340;
        border: 1px solid #DBE7F0;
        border-radius: 6px;
        font-size: 14px;
        padding: 6px;
        selection-background-color: #CCEFFF;
        selection-color: #1F3340;
    }
    QLineEdit:hover, QTextEdit:hover, QPlainTextEdit:hover, QComboBox:hover { border-color: #B3D6E9; }
    QLineEdit:focus, QTextEdit:focus, QPlainTextEdit:focus, QComboBox:focus {
        border: 2px solid #66CCFF;
        padding: 5px;
    }
    QLineEdit:disabled, QTextEdit:disabled, QPlainTextEdit:disabled, QComboBox:disabled {
        background: #EDF2F6;
        color: #6D7F8A;
        border-color: #DCE5EC;
    }
    QComboBox QLineEdit, QComboBox QLineEdit:focus {
        background: transparent;
        border: none;
        border-radius: 0;
        padding: 0;
    }
    QComboBox { padding-right: 28px; }
    QComboBox:focus { padding-right: 27px; }
    QComboBox::drop-down {
        subcontrol-origin: padding;
        subcontrol-position: top right;
        width: 26px;
        background: transparent;
        border: none;
        border-top-right-radius: 5px;
        border-bottom-right-radius: 5px;
    }
    QComboBox::down-arrow {
        image: url(gui:chevron_down.png);
        width: 12px;
        height: 8px;
    }
    QComboBox::drop-down:hover { background: #E6F4FC; }
    QComboBox QAbstractItemView {
        background: #FFFFFF;
        color: #1F3340;
        selection-background-color: #E6F4FC;
        selection-color: #1F3340;
        border: 1px solid #DBE7F0;
    }
    QPushButton {
        background: #FFFFFF;
        color: #304553;
        border: 1px solid #DBE7F0;
        border-radius: 6px;
        padding: 6px 12px;
        font-size: 14px;
        font-weight: 500;
    }
    QPushButton:hover { background: #E6F4FC; border-color: #B3D6E9; }
    QPushButton:pressed { background: #D6EDFA; }
    QPushButton:focus { border-color: #66CCFF; }
    QPushButton:disabled { background: #EDF2F6; color: #6D7F8A; border-color: #DCE5EC; }
    QTabWidget::pane { background: transparent; border: none; }
    QTabBar::tab {
        background: transparent;
        color: #526470;
        font-size: 14px;
        padding: 6px 16px;
        border: none;
        border-bottom: 2px solid transparent;
    }
    QTabBar::tab:selected { color: #1F3340; font-weight: 600; border-bottom-color: #66CCFF; }
    QTabBar::tab:hover { color: #66CCFF; }
    QTabBar::tab:disabled { color: #6D7F8A; border-bottom-color: #DCE5EC; }
    QScrollArea { background: transparent; border: none; }
""" + SCROLLBAR_STYLE

TITLE_STYLE = """
    QLabel { font-size: 20px; font-weight: 600; color: #1F3340; background: transparent; }
"""

PRIMARY_BUTTON_STYLE = """
    QPushButton {
        background: #66CCFF;
        color: #FFFFFF;
        border: 1px solid #66CCFF;
        border-radius: 8px;
        padding: 8px 14px;
        font-size: 14px;
        font-weight: 600;
    }
    QPushButton:hover { background: #4DC2FF; border-color: #4DC2FF; }
    QPushButton:pressed { background: #33A5EB; border-color: #33A5EB; }
    QPushButton:focus { border-color: #FFFFFF; }
    QPushButton:disabled { background: #D6E5ED; color: #6D7F8A; border-color: #D6E5ED; }
"""

TOOL_BUTTON_STYLE = """
    QPushButton {
        background: transparent; color: #1F3340; border: 1px solid transparent;
        border-radius: 6px; padding: 0;
    }
    QPushButton:hover { background: #E6F4FC; border-color: #DBE7F0; }
    QPushButton:pressed { background: #D6EDFA; }
    QPushButton:focus { border-color: #66CCFF; }
    QPushButton:disabled { background: #EDF2F6; color: #6D7F8A; border-color: #DCE5EC; }
"""

MENU_STYLE = """
    QMenu { background: #FFFFFF; color: #1F3340; border: 1px solid #DBE7F0; padding: 4px; font-size: 14px; }
    QMenu::item { padding: 7px 20px; border-radius: 4px; }
    QMenu::item:selected { background: #E6F4FC; color: #1F3340; }
    QMenu::item:disabled { color: #6D7F8A; }
"""

WINDOW_STYLE = DIALOG_STYLE + MENU_STYLE + """
    QWidget { font-family: "Microsoft YaHei UI", "Microsoft YaHei", "Segoe UI"; }
    QMainWindow, #historyContainer, #historyScroll, #chatPanel { background: #F2F8FC; border: none; }
    #chatToolbar { background: white; border-top: 1px solid #DBE7F0; border-bottom: 1px solid #DBE7F0; }
    QGroupBox { background: white; border: 1px solid #DBE7F0; border-radius: 6px;
                color: #1F3340; font-weight: 600; margin-top: 14px; padding-top: 10px; }
    QGroupBox::title { subcontrol-origin: margin; left: 10px; padding: 0 5px; }
    QListWidget { background: white; color: #1F3340; border: 1px solid #DBE7F0; border-radius: 6px; padding: 4px; }
    QListWidget::item { padding: 8px; margin: 3px; border-radius: 4px; }
    QListWidget::item:hover { background: #F2F8FC; }
    QListWidget::item:selected { background: #E6F4FC; color: #1F3340; }
    #hintLabel, #statusLabel { color: #526470; font-size: 12px; }
    #helpLabel { color: #304553; font-size: 13px; }
    QToolTip { background: white; color: #1F3340; border: 1px solid #DBE7F0; padding: 6px; }
"""

INPUT_STYLE = """
    QPlainTextEdit { background: white; color: #1F3340; margin: 6px; padding: 8px;
        padding-bottom: 42px; border: 1px solid #DBE7F0; border-radius: 8px;
        font-size: 16px; selection-background-color: #CCEFFF; selection-color: #1F3340; }
    QPlainTextEdit:focus { border: 2px solid #66CCFF; padding: 7px; padding-bottom: 41px; }
"""

VOLUME_STYLE = """
    QFrame { background: white; border: 1px solid #DBE7F0; border-radius: 6px; }
    QSlider::groove:vertical { background: #DBE7F0; width: 8px; border-radius: 4px; }
    QSlider::add-page:vertical { background: #66CCFF; border-radius: 4px; }
    QSlider::handle:vertical { background: white; border: 1px solid #B3D6E9;
        height: 14px; margin: -2px -4px; border-radius: 7px; }
"""

SETTINGS_STYLE = DIALOG_STYLE + """
    QFrame#settingsSection { background: white; border: 1px solid #DBE7F0; border-radius: 10px; }
    QLabel, QCheckBox, QRadioButton, QLineEdit, QPlainTextEdit, QComboBox, QSpinBox, QPushButton {
        font-size: 16px; color: #1F3340;
    }
    QTabBar::tab { font-size: 16px; padding: 10px 15px; }
    QRadioButton, QCheckBox { spacing: 8px; }
    QToolButton { background: transparent; border: none; border-radius: 14px; }
    QToolButton:hover, QToolButton:focus { background: #E6F4FC; }
    QLabel#hintLabel { font-size: 15px; color: #526470; }
    QPushButton:disabled, QCheckBox:disabled { color: #8193A0; }
"""
