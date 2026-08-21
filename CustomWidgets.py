# CustomWidgets.py
from PyQt6.QtWidgets import (QFrame, QVBoxLayout, QHBoxLayout, QLabel, QWidget,
                             QGraphicsDropShadowEffect)
from PyQt6.QtGui import QPixmap, QMouseEvent, QColor
from PyQt6.QtCore import Qt, pyqtSignal
from IconFallbacks import fallback_icon_text


class CategoryButton(QFrame):
    """
    自定义的侧边栏分类按钮，包含图标和文字。
    """
    clicked = pyqtSignal(str)  # 发出点击信号，并传递分类名称

    def __init__(self, text: str, icon_path: str, parent: QWidget | None = None):
        super().__init__(parent)
        self.category_name = text
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setProperty("class", "CategoryButton")
        self.setProperty("selected", "false")  # 自定义属性，用于QSS

        layout = QHBoxLayout(self)
        layout.setContentsMargins(30, 12, 20, 12)  # 增加内边距
        layout.setSpacing(15)

        # 选中状态指示条（初始隐藏）
        self.indicator = QFrame()
        self.indicator.setFixedWidth(4)
        self.indicator.setProperty("class", "CategoryIndicator")
        self.indicator.hide()

        icon_label = QLabel()
        # 加载图标，稍微调大一点
        pixmap = QPixmap(icon_path)
        if not pixmap.isNull():
             icon_label.setPixmap(pixmap.scaled(24, 24, Qt.AspectRatioMode.KeepAspectRatio,
                                                       Qt.TransformationMode.SmoothTransformation))
        else:
            icon_label.setText(fallback_icon_text(text, category=True))
            icon_label.setStyleSheet(
                'font-family: "Segoe UI Emoji", "Microsoft YaHei"; font-size: 18px;'
            )
        icon_label.setFixedWidth(28)
        icon_label.setAlignment(Qt.AlignmentFlag.AlignCenter)

        # 字体加粗一点 - 保存引用以便后续更新颜色
        self.text_label = QLabel(text)
        self.text_label.setProperty("class", "CategoryText")
        self.text_label.setStyleSheet("color: #1a1a1a; font-size: 11pt; font-weight: 500;")

        layout.addWidget(icon_label)
        layout.addWidget(self.text_label)
        layout.addStretch()

    def mousePressEvent(self, event: QMouseEvent):
        self.clicked.emit(self.category_name)
        super().mousePressEvent(event)

    def set_selected(self, is_selected: bool):
        # 通过设置属性来触发QSS样式的改变
        self.setProperty("selected", "true" if is_selected else "false")
        self.style().polish(self)  # 刷新样式

        # 直接更新文字颜色，因为QSS子组件选择器在PyQt6中不可靠
        if is_selected:
            self.text_label.setStyleSheet("color: #ffffff; font-size: 11pt; font-weight: bold;")
        else:
            self.text_label.setStyleSheet("color: #1a1a1a; font-size: 11pt; font-weight: 500;")


class FeatureButton(QFrame):
    """
    带阴影效果的块状功能按钮。
    """
    clicked = pyqtSignal()

    def __init__(self, text: str, icon_path: str, parent: QWidget | None = None):
        super().__init__(parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedSize(220, 140) # 长方形卡片看起来更现代

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(15)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)

        icon_label = QLabel()
        pixmap = QPixmap(icon_path)
        if not pixmap.isNull():
            icon_label.setPixmap(
                pixmap.scaled(48, 48, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
        else:
            icon_label.setText(fallback_icon_text(text))
            icon_label.setStyleSheet(
                'font-family: "Segoe UI Emoji", "Microsoft YaHei"; font-size: 32px;'
            )
        icon_label.setMinimumSize(48, 48)
        icon_label.setAlignment(Qt.AlignmentFlag.AlignCenter)

        text_label = QLabel(text)
        text_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        text_label.setWordWrap(True)
        text_label.setProperty("class", "FeatureTitle")

        layout.addWidget(icon_label)
        layout.addWidget(text_label)

        self.setProperty("class", "FeatureButton")

        # --- 添加更柔和的阴影效果 ---
        shadow = QGraphicsDropShadowEffect(self)
        shadow.setBlurRadius(20)
        shadow.setColor(QColor(0, 0, 0, 30)) # 更淡的阴影
        shadow.setOffset(0, 4)
        self.setGraphicsEffect(shadow)

    def mousePressEvent(self, event: QMouseEvent):
        self.clicked.emit()
        super().mousePressEvent(event)

    # 简单的 Hover 动画效果 (可选，这里先用逻辑实现一点点位移)
    def enterEvent(self, event):
        # 鼠标移入时，阴影加深
        self.graphicsEffect().setColor(QColor(0, 0, 0, 60))
        self.graphicsEffect().setOffset(0, 6)
        super().enterEvent(event)

    def leaveEvent(self, event):
        # 鼠标移出时，恢复
        self.graphicsEffect().setColor(QColor(0, 0, 0, 30))
        self.graphicsEffect().setOffset(0, 4)
        super().leaveEvent(event)
