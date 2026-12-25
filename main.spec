# -*- mode: python ; coding: utf-8 -*-
import os
import sys

sys.setrecursionlimit(sys.getrecursionlimit() * 5)


# PyInstaller 执行 spec 时不一定提供 __file__（取决于调用方式/版本）。
# 这里做兼容回退，避免 NameError。
_spec_file = globals().get("__file__", os.path.join(os.getcwd(), "main.spec"))
SPEC_DIR = os.path.abspath(os.path.dirname(_spec_file))
PROJECT_ROOT = SPEC_DIR

# Fail early when the selected build interpreter cannot import the GUI runtime.
# PyInstaller otherwise continues with a broken executable and only reports
# ``No module named 'PyQt6'`` after the user launches it.
try:
    import PyQt6  # noqa: F401
except ImportError as exc:
    raise RuntimeError(
        "PyQt6 is required to build this application; use the project's GUI-enabled Python environment."
    ) from exc

# 处理 torch/OpenMP 在构建分析阶段的重复加载冲突（libiomp5md.dll）
# 注意：这是兼容性兜底方案，优先保证可构建。
os.environ.setdefault("KMP_DUPLICATE_LIB_OK", "TRUE")
os.environ.setdefault("OMP_NUM_THREADS", "1")

PACKAGING_EXCLUDED_MODULES = {
    "modules.feature_ai_trainer",
    "modules.feature_web_crawler",
}


def get_modules_hidden_imports(project_root):
    hidden_imports = []
    modules_dir = os.path.join(project_root, "modules")
    if os.path.exists(modules_dir):
        for filename in os.listdir(modules_dir):
            if filename.endswith(".py") and filename != "__init__.py":
                module_name = f"modules.{filename[:-3]}"
                if module_name in PACKAGING_EXCLUDED_MODULES:
                    continue
                hidden_imports.append(module_name)
    return hidden_imports


def get_existing_datas(project_root):
    datas = []

    modules_dir = os.path.join(project_root, "modules")
    if os.path.exists(modules_dir):
        for entry in os.listdir(modules_dir):
            src = os.path.join(modules_dir, entry)
            if entry == "__pycache__":
                continue
            if entry.endswith(".py"):
                module_name = f"modules.{entry[:-3]}"
                if module_name in PACKAGING_EXCLUDED_MODULES:
                    continue
                datas.append((src, "modules"))
            elif os.path.isdir(src):
                datas.append((src, os.path.join("modules", entry)))
            else:
                datas.append((src, "modules"))

    # Keep only static application assets in the packaged build.
    # Large runtime/user data under project_root/data should be created or populated
    # after launch instead of being bundled into dist/.
    candidates = [
        (os.path.join(project_root, "assets"), "assets"),
        (os.path.join(project_root, "style.qss"), "."),
    ]
    datas.extend((src, dst) for src, dst in candidates if os.path.exists(src))
    return datas


dynamic_hidden_imports = get_modules_hidden_imports(PROJECT_ROOT)
datas = get_existing_datas(PROJECT_ROOT)

a = Analysis(
    [os.path.join(PROJECT_ROOT, "main.py")],
    pathex=[PROJECT_ROOT],
    binaries=[],
    datas=datas,
    hiddenimports=dynamic_hidden_imports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[os.path.join(PROJECT_ROOT, "hooks", "runtime_torch_omp.py")],
    excludes=[
        # 强制只使用 PyQt6，避免 PyInstaller 误收集到其它 Qt 绑定导致中止
        "PyQt5",
        "PyQt5.QtCore",
        "PyQt5.QtGui",
        "PyQt5.QtWidgets",
        "PySide2",
        "PySide6",
        "modules.feature_ai_trainer",
        "modules.feature_web_crawler",
        "torch",
        "torchvision",
        "pandas",
        "matplotlib",
        "playwright",
        "selenium",
    ],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='main',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='main',
)
