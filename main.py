import sys
import os  # Add os import
import ctypes
import faulthandler
import logging
# Force inclusion of modules for PyInstaller
# (Hidden imports are handled in main.spec now)
from modules.config_manager import migrate_data, CACHE_DIR # Import migration function

from PyQt6.QtWidgets import QApplication
from PyQt6.QtCore import Qt, qInstallMessageHandler
from PyQt6.QtGui import QFont, QIcon
from MainWindow import MainWindow


def resource_path(relative_path: str) -> str:
    """ Get absolute path to resource, works for dev and for PyInstaller """
    if getattr(sys, 'frozen', False):
        if hasattr(sys, '_MEIPASS'):
            base_path = sys._MEIPASS
        else:
            # Check for _internal folder (PyInstaller v6+ onedir mode)
            exe_dir = os.path.dirname(sys.executable)
            internal_dir = os.path.join(exe_dir, '_internal')
            if os.path.exists(internal_dir):
                base_path = internal_dir
            else:
                base_path = exe_dir
    else:
        base_path = os.path.dirname(os.path.abspath(__file__))

    return os.path.join(base_path, relative_path)


def load_stylesheet(filename: str) -> str:
    """
    加载外部 QSS 样式表文件
    Args:
        filename (str): QSS 样式表文件的路径
    Returns:
        str: 样式表文件的内容，如果文件未找到则返回空字符串
    """
    try:
        with open(filename, "r", encoding="utf-8") as f:
            return f.read()
    except FileNotFoundError:
        print(f"警告: 未找到样式表文件 '{filename}'。使用默认样式。")
        return ""
    except Exception as e:
        print(f"加载样式表时出错: {e}")
        return ""


_fault_log_handle = None


def install_runtime_diagnostics():
    """Persist Python and Qt crash context for intermittent native failures."""
    global _fault_log_handle
    try:
        os.makedirs(CACHE_DIR, exist_ok=True)
        log_path = os.path.join(CACHE_DIR, "runtime.log")
        logging.basicConfig(
            filename=log_path,
            level=logging.INFO,
            format="%(asctime)s %(levelname)s %(threadName)s %(message)s",
        )
        _fault_log_handle = open(
            os.path.join(CACHE_DIR, "runtime_faults.log"),
            "a",
            encoding="utf-8",
            buffering=1,
        )
        faulthandler.enable(_fault_log_handle, all_threads=True)

        def qt_message_handler(_mode, _context, message):
            logging.getLogger("qt").error(str(message))

        qInstallMessageHandler(qt_message_handler)
        logging.getLogger(__name__).info("application startup")
    except Exception:
        # Diagnostics must never prevent the application from starting.
        logging.getLogger(__name__).exception("failed to install runtime diagnostics")
if __name__ == "__main__":
    """
    PyQt6 应用程序的主入口点

    本脚本执行以下操作:
    1. 创建 QApplication 实例
    2. 加载外部样式表（如果可用）
    3. 创建并显示主窗口
    4. 启动应用程序事件循环
    """
    import argparse

    install_runtime_diagnostics()

    # Parse command line arguments
    parser = argparse.ArgumentParser(description='模块化桌面应用框架')
    parser.add_argument('--minimized', action='store_true',
                        help='启动时最小化到系统托盘')
    parser.add_argument('--safe-mode', action='store_true',
                        help='禁用自动草稿恢复和 Shell 外部调用，用于故障隔离')
    args = parser.parse_args()
    if args.safe_mode:
        os.environ["APP_SAFE_MODE"] = "1"

    # 设置 AppUserModelID 以确保任务栏图标并在 Windows 分组中正常显示
    try:
        # 这是一个任意字符串，但对于应用来说应该是唯一的
        myappid = 'mycompany.myproduct.subproduct.version'
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(myappid)
    except Exception:
        pass

    # Ensure data structure is correct before starting
    migrate_data()

    # 启用高 DPI 缩放 (解决分辨率不够清晰的问题)
    if hasattr(Qt.ApplicationAttribute, "AA_EnableHighDpiScaling"):
        QApplication.setAttribute(Qt.ApplicationAttribute.AA_EnableHighDpiScaling, True)
    if hasattr(Qt.ApplicationAttribute, "AA_UseHighDpiPixmaps"):
        QApplication.setAttribute(Qt.ApplicationAttribute.AA_UseHighDpiPixmaps, True)
    QApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)

    # 创建应用程序实例
    app = QApplication(sys.argv)

    # 设置应用程序图标
    # 尝试加载 assets/icon.ico 或 assets/icon.png
    icon_path = resource_path(os.path.join("assets", "icon.ico"))
    if not os.path.exists(icon_path):
        icon_path = resource_path(os.path.join("assets", "icon.png"))

    if os.path.exists(icon_path):
        app.setWindowIcon(QIcon(icon_path))

    # 强制设置全局字体，解决方块字/问号字问题
    font = QFont("Microsoft YaHei")
    font.setStyleHint(QFont.StyleHint.SansSerif)
    font.setFamilies(["Microsoft YaHei", "SimHei", "SimSun", "Segoe UI", "Arial"])
    font.setPointSize(10)
    app.setFont(font)

    # 加载样式表
    stylesheet = load_stylesheet(resource_path("style.qss"))
    if stylesheet:
        app.setStyleSheet(stylesheet)

    # 创建主窗口
    window = MainWindow()

    # 根据命令行参数决定是否显示窗口
    if args.minimized:
        # 启动时最小化到托盘 - 不显示窗口
        window.hide()
    else:
        # 正常显示窗口
        window.show()

    # 启动应用程序事件循环并退出
    sys.exit(app.exec())
