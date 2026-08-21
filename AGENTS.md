# AGENTS.md

## 项目定位
- 本项目是基于 PyQt6 的 Windows 桌面工具集合，面向文件管理、本地资源管理、媒体处理和个人效率场景。
- 主入口为 `main.py`，主窗口与模块调度集中在 `MainWindow.py`。
- 功能模块集中放在 `modules/`，自动注册文件使用 `feature_*.py` 命名。

## 技术栈
- Python 3.11+
- PyQt6
- unittest 测试
- PyInstaller 打包，配置文件为 `main.spec`
- Windows 本地运行环境，外部工具按模块接入 `ffmpeg`、`ffprobe` 等可执行文件

## 常用命令
- 启动应用：`python main.py`
- 托盘启动：`python main.py --minimized`
- 运行测试：`python -m unittest discover -s tests`
- 单文件语法检查：`python -m py_compile main.py MainWindow.py`
- 打包应用：`pyinstaller main.spec`

## 模块接入规范
- 新功能模块放入 `modules/feature_<name>.py`。
- 每个可展示模块提供顶层函数 `get_feature()`。
- `get_feature()` 返回 dict，并提供 `name`、`icon`、`category`、`widget`。
- `widget` 指向当前模块内的 PyQt6 组件类名。
- `name`、`icon`、`category` 使用字符串字面量或类级字符串属性，匹配 `MainWindow.py` 的 AST 静态解析。
- 入口组件继承 `QWidget`，由主窗口按需实例化并加入标签页。
- 模块分类优先使用现有分类：`通用`、`文件工具`、`工具集`、`系统管理`、`娱乐`。
- 需要固定在标签页的系统工具在 `get_feature()` 中设置 `"pinned_tab": True`。

## 工具模块实现模式
- 主组件类命名使用 `Feature<Name>Widget` 或 `<Name>Widget`，并设置 `feature_name` 类属性。
- 大型扫描工具使用 `Worker(QObject)` 承载任务，主组件用 `trigger_scan`、`trigger_stop` 信号驱动后台对象。
- 后台对象统一提供 `progress_update`、结果信号和 `finished` 信号。
- 可停止任务使用 `_is_running` 布尔值和 `threading.Event()` 记录运行状态。
- 大批量结果列表使用 `_pending_rows` 暂存数据，并用 `QTimer` 批量刷新表格或模型。
- 大结果表格使用 `QAbstractTableModel` 管理数据，筛选和排序通过 proxy model 接入。
- 小型后台网络任务使用 `QThread` 子类，并在组件上保存线程引用列表，例如 `_favicon_threads`。
- 自动保存和搜索过滤使用单次 `QTimer` 防抖，保存方法命名为 `_save_data()` 或 `save_data()`。
- JSON 读取方法命名为 `_load_data()` 或 `load_data()`，旧格式迁移逻辑放在读取方法内部。
- 删除、覆盖、批处理执行前使用 `QMessageBox.question(...)` 二次确认。
- 业务错误通过 `QMessageBox.warning(...)` 或 `QMessageBox.critical(...)` 展示给用户。
- 状态栏或标签文案使用 `update_status(...)` 或 `status_label.setText(...)` 更新当前步骤。

## 数据与状态
- 运行时数据统一通过 `modules/config_manager.py` 中的路径常量定位。
- 缓存文件写入 `CACHE_DIR`。
- 封面与图片资产写入 `COVERS_DIR` 或模块专属缓存目录。
- 用户配置写入 `APP_CONFIG_FILE`。
- 最近路径与轻量状态使用 `StateManager`。
- 新增状态键使用 `<module>_<purpose>` 格式，例如 `feature_b_folder`。
- JSON 文件使用 UTF-8 编码，并设置 `ensure_ascii=False` 保存中文内容。

## PyQt6 约定
- 耗时扫描、网络访问、媒体分析和批处理任务放入 `QThread` 或 `QProcess`。
- 后台任务通过 `pyqtSignal` 向界面发送进度、结果和错误信息。
- UI 组件更新集中在主线程槽函数中执行。
- 文件、目录选择器的初始路径读取 `StateManager().get_last_path(...)`。
- 用户完成选择后调用 `StateManager().set_last_path(...)` 保存路径。
- 全局视觉风格集中维护在 `style.qss`。
- 图标、样式和静态资源通过 `resource_path(...)` 获取路径。

## 打包约定
- `main.spec` 负责收集 `modules/feature_*.py`、`assets/` 和 `style.qss`。
- 需要进入发行包的模块同步加入 `main.spec` 的动态导入路径。
- 体积较大的训练、爬虫、浏览器自动化依赖保持按需安装和按需运行。
- PyInstaller 运行时兼容逻辑放在 `hooks/`。
- 打包后的运行时数据由应用启动时创建在本地 `data/` 目录。

## 测试约定
- 纯函数、数据快照、缓存键、命令构造优先写入 `tests/`。
- 涉及 PyQt6 的单元测试使用轻量 stub 隔离界面依赖。
- 修改 `modules/feature_b.py` 后运行 `python -m unittest tests.test_feature_b_result_persistence`。
- 修改 ASMR 管理逻辑后运行 `python -m unittest tests.test_asmr_manager_safety`。
- 修改动漫图片或日历缓存逻辑后运行 `python -m unittest tests.test_anime_calendar_images`。
- 修改 Docx 编辑器后运行 `python -m unittest tests.test_docx_editor_behavior`。

## 代码组织
- 跨模块共享配置、路径和迁移逻辑放入 `modules/config_manager.py`。
- 元数据源适配放入 `modules/metadata/`，并通过 manager 层聚合调用。
- 单个功能模块内部按“常量、纯函数、后台任务、UI 组件、注册函数”分组组织。
- `get_feature()` 放在文件顶部或末尾，并保持返回字段形状稳定。
- 外部命令参数使用列表形式传入 `subprocess`、`QProcess` 或构造函数。
- 文件路径进入存储前调用 `os.path.normpath(...)`。

## 提交与交付
- 修改行为时同步更新或新增对应 `tests/` 用例。
- 交付前至少运行与修改范围匹配的 unittest 命令。
- 涉及启动、托盘、模块加载、样式和打包路径的变更，同时运行 `python -m py_compile main.py MainWindow.py`。
