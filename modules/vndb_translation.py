"""
VNDB 标签汉化模块
提供 VNDB 标签的中文翻译功能
基于 VNDBTranslatorLib 用户脚本的翻译数据
"""

# VNDB 标签翻译字典
VNDB_TAG_TRANSLATIONS = {
    # 主要标签类别
    "Theme": "主题",
    "Style": "开发特点",
    "Character": "角色",
    "Hero": "男主角",
    "Heroine": "女主角",
    "Major Antagonist": "主要对手",
    "Plot": "剧情",
    "Ending": "结局",
    "Routes": "路线",
    "Type": "类型",
    "Setting": "设定",
    "Scene": "场景",
    "Time Period": "时间段",
    "Universe": "宇宙",
    "Content": "内容",
    "Sexual content": "色情内容",
    "Technical": "技术相关",

    # 内容标签
    "Sexual Content": "色情内容",
    "Male Protagonist": "男性主人公",
    "Penetrative Sex": "插入式做爱",
    "No Sexual Content": "无色情内容",
    "Student": "学生",
    "Multiple Endings": "多分支结局",
    "High Sexual Content": "大量色情内容",
    "Fantasy": "奇幻",
    "Romance": "恋爱",
    "Female Protagonist": "女性主人公",
    "Drama": "戏剧",
    "Nukige": "拔作",
    "Non-penetrative Sex": "非插入式做爱",
    "Protagonist with a Face": "主人公露过正脸",
    "Blowjob": "口交",
    "Group Sex": "群交",
    "Student Heroine": "学生女主角",
    "Darker Sexual Contents": "黑暗的色情内容",
    "Sexual Harassment": "性骚扰",
    "Defloration": "破处",
    "Rape": "强奸",
    "School": "学校",
    "Other Gameplay Elements": "其他游戏性元素",
    "High School Student": "高中生",
    "Fictional Beings": "虚构物种",
    "Doggy Style": "后入式",
    "BDSM": "BDSM",
    "Earth": "地球",
    "Cowgirl": "女上位",
    "Big Breast Sizes Heroine": "大胸女主角",
    "Sexual Devices": "性玩具",
    "High School Student Heroine": "高中生女主角",
    "Customization": "捏人或捏物",
    "Comedy": "喜剧",
    "Bad Ending(s)": "坏结局",
    "Modern Day": "现代",
    "Anal Penetration": "肛门插入",
    "Student Protagonist": "学生主人公",
    "Linear Plot": "无分支/选项无影响",
    "Nameable Character(s)": "角色可命名",
    "Nameable Protagonist": "主人公可命名",
    "Incest": "乱伦",
    "Boobjob": "乳交",
    "Missionary Position": "传教士体位",
    "Otome Game": "乙女类游戏",
    "Health Issues": "角色身体健康问题",
    "Cunnilingus": "舔穴",
    "Mystery": "悬疑",
    "Non-human Heroine": "非人类女主角",
    "Single Ending": "单结局",
    "Outdoor Sex": "室外做爱",
    "Changing Perspective": "视角切换",
    "Modern Day Earth": "现代地球",
    "Psychological Problems": "心理健康问题",
    "Handjob": "手交",
    "Organizations": "组织",
    "Bondage": "捆绑",
    "Heroine with Big Breasts": "大胸女主角",
    "Masturbation": "自慰",
    "Sex in Public Places": "公共场所做爱",
    "Fingering": "指交",
    "Crime": "犯罪情节",
    "Science Fiction": "科幻",
    "Voice Acting": "配音",
    "Lesbian Sex": "女性之间做爱",
    "Standing Sex": "站立式",
    "Naked Sprites": "裸体立绘",
    "Sitting Sex": "坐姿做爱",
    "Only a Single Heroine": "单女主角",
    "Adult Heroine": "成人女主角",
    "Loli Heroine": "萝莉女主角",
    "Sixty-nine": "69式",
    "Branching Plot": "分支剧情",
    "Monsters": "怪物",
    "Relationship Problems": "感情危机",
    "Adult Protagonist": "成人主人公",
    "Kinetic Novel": "视觉小说(无选项)",
    "Multiple Penetration": "多重插入",
    "Vibrators": "振动棒",
    "Event CGs": "事件CG",
    "Pregnancy": "怀孕",

    # 角色相关
    "Protagonist's Sister as a Heroine": "主人公的姐姐或妹妹为女主角",
    "Anal Sex": "肛交",
    "Heroine with Glasses": "眼镜娘女主角",
    "Fighting Heroine": "有武力的女主角",
    "Mythical Setting": "取材自神话传说",
    "Only Virgin Heroines": "全处女主角",
    "Harem Ending": "后宫结局",
    "Brother/Sister Incest": "兄弟姐妹间做爱",
    "Protagonist's Childhood Friend as a Heroine": "主人公的幼驯染女主角",
    "Other Perspectives": "其他人视角",
    "Blood-related Incest": "血缘乱伦",
    "Modern Day Japan": "现代日本",
    "Sex with Protagonist Only": "仅主人公有性爱场景",
    "Side Portraits": "文本框旁副立绘",
    "Divine Beings": "神性众生",
    "Bukkake": "颜射",
    "Violence": "暴力",
    "Twin Tail Heroine": "双马尾女主角",
    "Pregnant Sex": "孕交",
    "Immortal Heroine": "永生的女主角",
    "Jealousy": "嫉妒",
    "High School": "高中",
    "Tsundere Heroine": "傲娇女主角",
    "Protagonist with a Sprite": "主人公有立绘",
    "High School Student Protagonist": "高中生主人公",
    "Action": "动作",

    # 游戏类型
    "Nakige": "暖人心田",
    "Body Swapping": "身体互换",
    "Possession": "附体",
    "Time Travel": "时间旅行",
    "Magic": "魔法",
    "Superpowers": "超能力",
    "Horror": "恐怖",
    "Slice of Life": "日常片段",
    "Pure Love Story": "纯爱故事",
    "School Life Comedy": "校园生活喜剧",
    "Slice of Life Comedy": "生活片段喜剧",
    "Love Triangle": "三角恋",
    "Revenge": "复仇",
    "Forbidden Love": "禁忌之爱",
    "War": "战争",
    "Medieval Fantasy": "中世纪奇幻",
    "Future": "未来",
    "Future Earth": "未来地球",
    "Past": "过去",
    "Past Japan": "过去日本",
    "Past Earth": "过去地球",

    # 角色属性
    "Tsundere": "傲娇",
    "Yandere": "病娇",
    "Kuudere": "酷娇",
    "Dandere": "弱气",
    "Deredere": "一见钟情",
    "Coodere": "冷娇",
    "Mayadere": "魔性傲娇",
    "Childhood Friend": "青梅竹马",
    "Maid": "女仆",
    "Nurse": "护士",
    "Teacher": "教师",
    "Student Council President": "学生会长",
    "Idol": "偶像",
    "Princess": "公主",
    "Vampire": "吸血鬼",
    "Demon": "恶魔",
    "Angel": "天使",
    "Ghost": "幽灵",
    "Robot": "机器人",
    "Alien": "外星人",
    "Elf": "精灵",

    # 外貌特征
    "Twin Tails": "双马尾",
    "Ponytail": "马尾辫",
    "Short Hair": "短发",
    "Long Hair": "长发",
    "Ahoge": "呆毛",
    "Glasses": "眼镜",
    "Big Breasts": "丰满的胸部",
    "Small Breasts": "贫乳",
    "Kemonomimi": "兽耳",
    "Nekomimi": "猫耳",
    "Blonde": "金发",
    "Black Hair": "黑发",
    "White Hair": "白发",
    "Red Hair": "红发",
    "Blue Hair": "蓝发",
    "Pink Hair": "粉发",

    # 性格特征
    "Kind": "善良",
    "Shy": "害羞",
    "Energetic": "精力充沛",
    "Serious": "严肃",
    "Lazy": "懒惰",
    "Genius": "天才",
    "Airhead": "笨蛋",
    "Brocon": "兄控弟控",
    "Siscon": "姐控妹控",
    "Pervert": "好色",
    "Otaku": "御宅族",
    "Bookworm": "书呆子",

    # 游戏设置
    "ADV": "ADV",
    "NVL": "文本占据大部分画面",
    "RPG": "RPG",
    "Simulation Game": "SLG",
    "Strategy Game": "策略游戏",
    "Action Game": "动作游戏",
    "Puzzle Game": "解谜游戏",
    "3D Graphics": "3D图形",
    "Pixel Art": "像素风格",
    "No Opening Movie": "无OP",
    "No Gallery": "没有画廊",
    "Few Choices": "选项少",
    "Lots of Choices": "大量选项",

    # 语言
    "Japanese": "日语",
    "English": "英语",
    "Chinese": "中文",
    "Chinese (simplified)": "中文(简体)",
    "Chinese (traditional)": "中文(繁体)",
    "Korean": "韩语",

    # 其他常用
    "Voiced": "有配音",
    "Partially Voiced": "部分配音",
    "Fully Voiced": "全程配音",
    "No Voice": "无配音",
    "Free": "免费",
    "Commercial": "商业",
    "Doujin": "同人",
    "Freeware": "免费软件",
    "Complete": "完结",
    "Ongoing": "连载中",
    "Cancelled": "已取消",
}

# 特征翻译（用于角色特征）
VNDB_TRAIT_TRANSLATIONS = {
    # 身体
    "Hair": "毛发",
    "Eyes": "眼睛",
    "Body": "身体",
    "Clothes": "服装",
    "Items": "物品",
    "Personality": "性格",
    "Role": "角色",
    "Engages in": "主动",
    "Subject of": "被动",
    "Engages in (Sexual)": "主动(性)",
    "Subject of (Sexual)": "被动(性)",

    # 颜色
    "Brown": "棕色",
    "Black": "黑色",
    "White": "白色",
    "Blond": "金发",
    "Pink": "粉色",
    "Blue": "蓝色",
    "Green": "绿色",
    "Red": "红色",
    "Violet": "紫色",
    "Amber": "琥珀色",

    # 发型
    "Ponytail": "马尾辫",
    "Twin Tails": "双马尾",
    "Side Tail": "侧单马尾",
    "Braid": "辫子",
    "Short": "短发",
    "Long": "长发",
    "Shoulder-length": "齐肩短发",
    "Waist Length+": "齐腰长发",
    "Ahoge": "呆毛",
    "Antenna": "多个呆毛",
    "Blunt Bangs": "平刘海",
    "Sidehair": "侧发",

    # 身材
    "Slim": "苗条",
    "Average": "普通",
    "Muscular": "肌肉发达",
    "Pale": "白皙",
    "Tan": "小麦色",
    "Teen": "青少年",
    "Adult": "成年",
    "Kid": "儿童",
    "Young-adult": "青年",

    # 胸部
    "Big Breasts": "丰满的胸部",
    "Medium Breasts": "普通的胸部",
    "Small Breasts": "贫乳",
    "Huge Breasts": "巨乳",
    "Flat Chest": "平胸",

    # 服装
    "School Uniform": "校服",
    "Sailor School Uniform": "水手校服",
    "Maid's Dress": "女仆装",
    "Dress": "连衣裙",
    "Kimono": "和服",
    "Yukata": "浴衣",
    "Bikini": "比基尼",
    "Swimsuit": "泳装",
    "Apron": "围裙",
    "Glasses": "眼镜",

    # 性格
    "Kind": "善良",
    "Friendly": "友善",
    "Shy": "害羞",
    "Energetic": "精力充沛",
    "Serious": "严肃",
    "Lazy": "懒惰",
    "Honest": "真诚",
    "Smart": "聪明",
    "Genius": "天才",
    "Airhead": "笨蛋",
    "Bookworm": "书呆子",
    "Otaku": "御宅族",
    "Pervert": "好色",
    "Confident": "自信",
    "Timid": "胆小",
    "Clumsy": "笨拙",
    "Hardworker": "勤奋",
    "Carefree": "无忧无虑",
    "Mysterious": "神秘",
    "Protective": "保护",
    "Possessive": "占有欲",
    "Brocon": "兄控弟控",

    # 角色
    "Protagonist": "主人公",
    "Main character": "主要人物",
    "Side character": "次要人物",
    "Childhood Friend": "青梅竹马",
    "Friend": "朋友",
    "Classmate": "同班同学",
    "Schoolmate": "同校同学",
    "Kouhai": "后辈",
    "Senpai": "前辈",
    "Teacher": "老师",
    "Student": "学生",
    "Mother": "母亲",
    "Father": "父亲",
    "Sister": "姐妹",
    "Brother": "兄弟",
    "Daughter": "女儿",
    "Son": "儿子",
    "Girlfriend": "女朋友",
    "Boyfriend": "男朋友",

    # 职业
    "Student Council President": "学生会长",
    "Student Club Member": "学生社团成员",
    "Student Club President": "学生社团社长",
    "Idol": "偶像",
    "Maid": "女仆",
    "Nurse": "护士",
    "Cook": "厨师",
    "Shopkeeper": "店主",
    "Detective": "侦探",
    "Researcher": "科研人员",

    # 其他
    "Virgin": "处女",
    "Non-virgin": "非处女",
    "Voiced by": "声优",
}


def translate_vndb_tag(tag: str) -> str:
    """
    翻译 VNDB 标签为中文

    Args:
        tag: VNDB 英文标签

    Returns:
        中文翻译，如果没有找到翻译则返回原文
    """
    # 精确匹配
    if tag in VNDB_TAG_TRANSLATIONS:
        return VNDB_TAG_TRANSLATIONS[tag]

    # 尝试不区分大小写匹配
    tag_lower = tag.lower()
    for key, value in VNDB_TAG_TRANSLATIONS.items():
        if key.lower() == tag_lower:
            return value

    # 尝试匹配特征翻译
    if tag in VNDB_TRAIT_TRANSLATIONS:
        return VNDB_TRAIT_TRANSLATIONS[tag]

    for key, value in VNDB_TRAIT_TRANSLATIONS.items():
        if key.lower() == tag_lower:
            return value

    return tag


def translate_vndb_trait(trait: str) -> str:
    """
    翻译 VNDB 角色特征为中文

    Args:
        trait: VNDB 英文特征

    Returns:
        中文翻译，如果没有找到翻译则返回原文
    """
    # 精确匹配
    if trait in VNDB_TRAIT_TRANSLATIONS:
        return VNDB_TRAIT_TRANSLATIONS[trait]

    # 尝试不区分大小写匹配
    trait_lower = trait.lower()
    for key, value in VNDB_TRAIT_TRANSLATIONS.items():
        if key.lower() == trait_lower:
            return value

    # 尝试从标签翻译中查找
    if trait in VNDB_TAG_TRANSLATIONS:
        return VNDB_TAG_TRANSLATIONS[trait]

    for key, value in VNDB_TAG_TRANSLATIONS.items():
        if key.lower() == trait_lower:
            return value

    return trait


def translate_tags_list(tags: list) -> list:
    """
    翻译标签列表

    Args:
        tags: 英文标签列表

    Returns:
        中文翻译后的标签列表
    """
    return [translate_vndb_tag(tag) for tag in tags]


def get_all_translations() -> dict:
    """
    获取所有翻译

    Returns:
        合并后的翻译字典
    """
    result = {}
    result.update(VNDB_TAG_TRANSLATIONS)
    result.update(VNDB_TRAIT_TRANSLATIONS)
    return result

