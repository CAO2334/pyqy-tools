"""Text icons used when an optional image asset is unavailable."""

_CATEGORY_FALLBACK_ICONS = {
    "通用": "⭐",
    "工具集": "🧰",
    "系统管理": "🖥️",
    "文件工具": "📁",
    "娱乐": "🎮",
    "未分类": "📦",
}

_FEATURE_FALLBACK_ICONS = {
    "一键启动": "🚀",
    "文件归档器": "🗂️",
    "动漫管理": "📺",
    "ASMR管理": "🎧",
    "Docx 编辑器": "📝",
    "论文编辑": "📄",
    "视频筛选器": "🎞️",
    "AI训练前端": "🧠",
    "ComfyUI 提示词转换": "✨",
    "双盘重复文件检查": "🔍",
    "子文件夹压缩率扫描": "🗜️",
    "备忘录": "📒",
    "网页爬虫": "🕸️",
    "系统监控": "📊",
    "定时关机": "⏱️",
    "窗口置顶工具": "📌",
    "游戏库": "🎮",
}


def fallback_icon_text(text: str, *, category: bool = False) -> str:
    """Return a readable icon when a configured image resource is unavailable."""
    icon_map = _CATEGORY_FALLBACK_ICONS if category else _FEATURE_FALLBACK_ICONS
    return icon_map.get(text, "📦" if category else "🛠️")
