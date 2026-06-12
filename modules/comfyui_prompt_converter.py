import json
import os
import re

try:
    from .config_manager import CONFIG_DIR
except ImportError:
    from config_manager import CONFIG_DIR


SECTION_NAMES = [
    "Scene Composition",
    "Character 1 Prompt",
    "Character 2 Prompt",
    "Background Elements",
]

SECTION_PATTERN = re.compile(
    r"(Scene Composition|Character 1 Prompt|Character 2 Prompt|Background Elements)\s*:\s*",
    re.IGNORECASE,
)
WEIGHT_PATTERN = re.compile(r"(\d+(?:\.\d+)?)::(.*?)::")
STYLE_PRESETS = {
    "none": "",
    "default": "(masterpiece, best quality:1.2), soft lighting",
    "cinematic": "(masterpiece, best quality:1.2), cinematic lighting, volumetric light, dramatic shadows",
    "anime_soft": "(best quality, amazing quality:1.2), anime coloring, soft lighting, delicate shading",
    "sunset_drama": "(masterpiece, best quality:1.2), sunset glow, golden hour, dramatic lighting, rich contrast",
}
PRESET_FILE = os.path.join(CONFIG_DIR, "comfyui_prompt_presets.json")


def strip_wrapper_markers(raw_text):
    """移除输入文本外围的 image### 和 ### 标记。"""
    text = str(raw_text or "").strip()
    text = re.sub(r"^\s*image###", "", text, flags=re.IGNORECASE)
    text = re.sub(r"###\s*$", "", text)
    return text.strip()


def normalize_section_name(name):
    """将分段名称统一成固定写法，便于后续字典访问。"""
    lowered = str(name or "").strip().lower()
    mapping = {
        "scene composition": "Scene Composition",
        "character 1 prompt": "Character 1 Prompt",
        "character 2 prompt": "Character 2 Prompt",
        "background elements": "Background Elements",
    }
    return mapping.get(lowered, str(name or "").strip())


def parse_structured_prompt(raw_text):
    """解析结构化提示词，返回各分段内容字典。"""
    cleaned_text = strip_wrapper_markers(raw_text)
    parts = SECTION_PATTERN.split(cleaned_text)

    sections = {name: "" for name in SECTION_NAMES}
    if len(parts) <= 1:
        return sections

    prefix = parts[0].strip()
    if prefix:
        sections["Scene Composition"] = prefix

    for index in range(1, len(parts), 2):
        section_name = normalize_section_name(parts[index])
        section_value = parts[index + 1].strip() if index + 1 < len(parts) else ""
        if section_name in sections:
            sections[section_name] = section_value

    return sections


def convert_novelai_weights(text):
    """将 NovelAI 权重语法转换为 ComfyUI 格式。"""
    return WEIGHT_PATTERN.sub(lambda match: f"({match.group(2).strip()}:{match.group(1)})", str(text or ""))


def clean_prompt_fragment(text):
    """清洗并转换单个提示词片段。"""
    cleaned = str(text or "")
    cleaned = convert_novelai_weights(cleaned)
    cleaned = cleaned.replace("|", ", ")
    cleaned = re.sub(r"\bBREAK\b", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s+", " ", cleaned)
    cleaned = re.sub(r"\s*,\s*", ", ", cleaned)
    cleaned = re.sub(r"(?:,\s*){2,}", ", ", cleaned)
    return cleaned.strip(" ,")


def merge_prompt_parts(parts):
    """将多个提示词片段按 ComfyUI 常见格式拼接。"""
    normalized_parts = []
    for part in parts:
        cleaned_part = clean_prompt_fragment(part)
        if cleaned_part:
            normalized_parts.append(cleaned_part)
    merged = ", ".join(normalized_parts)
    merged = re.sub(r"\s*,\s*", ", ", merged)
    merged = re.sub(r"(?:,\s*){2,}", ", ", merged)
    return merged.strip(" ,")


def list_style_presets():
    """返回当前可用的前置提示词预设名称列表。"""
    presets = get_all_style_presets()
    return list(presets.keys())


def load_custom_style_presets():
    """从本地加载用户自定义前置提示词预设。"""
    if not os.path.exists(PRESET_FILE):
        return {}
    try:
        with open(PRESET_FILE, "r", encoding="utf-8") as file:
            data = json.load(file)
        if not isinstance(data, dict):
            return {}
        normalized = {}
        for key, value in data.items():
            clean_key = str(key or "").strip().lower()
            clean_value = clean_prompt_fragment(value)
            if clean_key and clean_value:
                normalized[clean_key] = clean_value
        return normalized
    except Exception:
        return {}


def save_custom_style_presets(custom_presets):
    """保存用户自定义前置提示词预设。"""
    os.makedirs(CONFIG_DIR, exist_ok=True)
    payload = {}
    for key, value in dict(custom_presets or {}).items():
        clean_key = str(key or "").strip().lower()
        clean_value = clean_prompt_fragment(value)
        if clean_key and clean_value:
            payload[clean_key] = clean_value
    with open(PRESET_FILE, "w", encoding="utf-8") as file:
        json.dump(payload, file, ensure_ascii=False, indent=2)


def get_all_style_presets():
    """返回内置预设与自定义预设的合并结果。"""
    merged = dict(STYLE_PRESETS)
    merged.update(load_custom_style_presets())
    return merged


def get_style_template(style_template="", preset_name=None):
    """根据显式模板或预设名称返回最终前置提示词。"""
    explicit_template = clean_prompt_fragment(style_template)
    if explicit_template:
        return explicit_template

    if preset_name:
        preset_key = str(preset_name).strip().lower()
        presets = get_all_style_presets()
        if preset_key not in presets:
            available = ", ".join(list_style_presets())
            raise ValueError(f"未知的前置提示词预设: {preset_name}。可用预设: {available}")
        return clean_prompt_fragment(presets[preset_key])

    return ""


def create_or_update_style_preset(preset_name, style_template):
    """创建或更新一个自定义前置提示词预设。"""
    clean_name = str(preset_name or "").strip().lower()
    clean_template = clean_prompt_fragment(style_template)
    if not clean_name:
        raise ValueError("预设名称不能为空。")
    if clean_name in STYLE_PRESETS:
        raise ValueError("该名称已被内置预设占用，请换一个名字。")
    if not clean_template:
        raise ValueError("预设内容不能为空。")

    custom_presets = load_custom_style_presets()
    custom_presets[clean_name] = clean_template
    save_custom_style_presets(custom_presets)
    return clean_template


def delete_style_preset(preset_name):
    """删除一个自定义前置提示词预设。"""
    clean_name = str(preset_name or "").strip().lower()
    if not clean_name:
        raise ValueError("预设名称不能为空。")
    if clean_name in STYLE_PRESETS:
        raise ValueError("内置预设不允许删除。")

    custom_presets = load_custom_style_presets()
    if clean_name not in custom_presets:
        raise ValueError("未找到该自定义预设。")
    del custom_presets[clean_name]
    save_custom_style_presets(custom_presets)


def generate_comfyui_prompt(raw_text, style_template):
    """将结构化提示词转换为 ComfyUI 标准字符串。"""
    sections = parse_structured_prompt(raw_text)
    ordered_parts = [
        style_template,
        sections.get("Scene Composition", ""),
        sections.get("Character 1 Prompt", ""),
        sections.get("Character 2 Prompt", ""),
        sections.get("Background Elements", ""),
    ]
    return merge_prompt_parts(ordered_parts)


def generate_comfyui_prompt_with_preset(raw_text, preset_name=None, style_template=""):
    """支持前置提示词预设的 ComfyUI 提示词生成函数。"""
    resolved_template = get_style_template(style_template=style_template, preset_name=preset_name)
    return generate_comfyui_prompt(raw_text, resolved_template)


def preview_prompt_sections(raw_text, style_template="", preset_name=None):
    """返回调试预览信息，便于检查 section 解析和最终拼接结果。"""
    sections = parse_structured_prompt(raw_text)
    resolved_template = get_style_template(style_template=style_template, preset_name=preset_name)
    cleaned_sections = {key: clean_prompt_fragment(value) for key, value in sections.items()}
    return {
        "style_template": resolved_template,
        "scene_composition": cleaned_sections.get("Scene Composition", ""),
        "character_1_prompt": cleaned_sections.get("Character 1 Prompt", ""),
        "character_2_prompt": cleaned_sections.get("Character 2 Prompt", ""),
        "background_elements": cleaned_sections.get("Background Elements", ""),
        "final_prompt": generate_comfyui_prompt(raw_text, resolved_template),
    }


if __name__ == "__main__":
    sample_raw_text = """image###Scene Composition:sfw, duo, face to face, tension, side view, waist up, close-up,
Character 1 Prompt:in right side|1girl, nagasaki soyo (bang dream!), bishoujo, brown hair, long hair, wavy hair, parted bangs, blue eyes, 1.5::gigantic breasts::, tsukinomori uniform, dark blue sailor collar, grey bowtie, tightly fitting clothes, clothes bulge, holding bag, clenched hand, muscle tension, looking at another, facing another, wide eyes, dilated pupils, shocked, surprised, closed mouth, pale lips, frowning, no smile BREAK
Character 2 Prompt:in left side|1girl, chihaya anon (bang dream!), pink hair, medium hair, grey eyes, haneoka uniform, grey blazer, open clothes, white shirt, light brown sweater vest, red lattice skirt, pleated skirt, facing another, looking at another BREAK
Background Elements:outdoors, street, stone pavement, tree, sunset, golden hour, dramatic shadows, depth of field###"""

    sample_style_template = "(masterpiece, best quality:1.2), soft lighting"
    comfyui_prompt = generate_comfyui_prompt(sample_raw_text, sample_style_template)
    comfyui_prompt_with_preset = generate_comfyui_prompt_with_preset(
        sample_raw_text,
        preset_name="cinematic",
    )

    print("ComfyUI Prompt:")
    print(comfyui_prompt)
    print()
    print("ComfyUI Prompt With Preset:")
    print(comfyui_prompt_with_preset)
