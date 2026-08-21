import json
import os
import re
import subprocess
import sys
import time
import datetime
import urllib.request
import zipfile
import itertools
import importlib.util
import socket

from PyQt6.QtCore import QObject, QThread, Qt, QTimer, pyqtSignal, pyqtSlot
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import (
    QWidget,
    QVBoxLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QFrame,
    QLineEdit,
    QFileDialog,
    QCheckBox,
    QSpinBox,
    QDoubleSpinBox,
    QComboBox,
    QTextEdit,
    QMessageBox,
    QGridLayout,
    QTableWidget,
    QTableWidgetItem,
    QInputDialog,
    QHeaderView,
    QTabWidget,
    QProgressBar,
    QMenu,
    QListWidget,
    QScrollArea,
    QStackedWidget,
)
from PyQt6.QtCore import QUrl

from .config_manager import DATA_DIR
from .shell_gateway import ShellGateway

try:
    import psutil
except Exception:
    psutil = None

try:
    import optuna
except Exception:
    optuna = None


AI_TRAINER_DIR = os.path.join(DATA_DIR, "ai_trainer")
AI_TRAINER_LAST_CONFIG = os.path.join(AI_TRAINER_DIR, "last_config.json")
AI_DATASET_DIR = os.path.join(AI_TRAINER_DIR, "datasets")
AI_PREVIEW_DIR = os.path.join(AI_TRAINER_DIR, "previews")
AI_TB_LOGS_DIR = os.path.join(AI_TRAINER_DIR, "logs")
AI_CONFIG_PRESETS_DIR = os.path.join(AI_TRAINER_DIR, "configs")

MODE_LOCAL = "local"
MODE_NET_DATASET = "net_dataset"
MODE_TRANSFER = "transfer_learning"


def get_feature():
    return {
        "name": "AI训练前端",
        "widget": FeatureAITrainerWidget,
        "category": "工具集",
        "icon": "assets/icons/ai_trainer.png",
    }


class AITrainerWorker(QObject):
    log_update = pyqtSignal(str)
    status_update = pyqtSignal(str)
    metric_update = pyqtSignal(dict)
    finished = pyqtSignal(str)

    def __init__(self):
        super().__init__()
        self._is_running = False
        self._process = None
        self._stdout_log_fp = None
        self._epoch_metrics = {}
        self._current_log_dir = ""

    @pyqtSlot(dict)
    def start_new_task(self, config):
        if self._is_running:
            return
        self._is_running = True
        self._process = None
        self._epoch_metrics = {}
        try:
            script_path = str(config.get("script_path", "")).strip()
            if not script_path or not os.path.isfile(script_path):
                self.finished.emit("错误: 训练脚本路径无效。")
                return

            python_exe = str(config.get("python_exe", "")).strip() or sys.executable
            runtime_config = dict(config)
            runtime_config = self._prepare_network_dataset(runtime_config)
            log_dir = self._build_task_log_dir(runtime_config)
            runtime_config["log_dir"] = log_dir
            config_path = self._write_temp_runtime_config(runtime_config)
            pass_args = bool(runtime_config.get("pass_common_args", False))
            command = [python_exe, script_path]
            if pass_args:
                command.extend(self._build_common_args(runtime_config))
            command.extend(["--log-dir", log_dir])
            extra_args = str(runtime_config.get("extra_args", "")).strip()
            if extra_args:
                command.extend(extra_args.split())

            env = os.environ.copy()
            env["AI_TRAINER_CONFIG"] = config_path
            env["PYTHONUNBUFFERED"] = "1"
            selected_device = str(runtime_config.get("device_selection", "cpu")).strip().lower()
            if selected_device == "cpu":
                env["CUDA_VISIBLE_DEVICES"] = ""
            elif selected_device.startswith("gpu:"):
                gpu_idx = selected_device.split(":", 1)[1].strip()
                if gpu_idx.isdigit():
                    env["CUDA_VISIBLE_DEVICES"] = gpu_idx
            self.status_update.emit("正在启动训练进程...")
            self.log_update.emit(f"$ {' '.join(command)}")
            self.log_update.emit(f"[train] log_dir={log_dir}")
            self._open_stdout_log(log_dir)

            creation_flags = 0
            if os.name == "nt" and hasattr(subprocess, "CREATE_NO_WINDOW"):
                creation_flags = subprocess.CREATE_NO_WINDOW

            self._process = subprocess.Popen(
                command,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
                universal_newlines=True,
                env=env,
                creationflags=creation_flags,
            )

            while self._is_running and self._process and self._process.poll() is None:
                line = self._process.stdout.readline()
                if not line:
                    time.sleep(0.05)
                    continue
                clean_line = line.rstrip("\n")
                self.log_update.emit(clean_line)
                self._write_stdout_log(clean_line)
                self._parse_and_emit_metrics(clean_line)

            if self._process and self._process.poll() is None and not self._is_running:
                self._process.kill()
                self.finished.emit("训练已停止。")
                return

            code = self._process.returncode if self._process else -1
            if code == 0:
                self.finished.emit("训练任务完成。")
            else:
                self.finished.emit(f"训练进程退出码: {code}")
        except Exception as e:
            self.finished.emit(f"训练失败: {e}")
        finally:
            self._is_running = False
            self._process = None
            self._close_stdout_log()
            self._epoch_metrics = {}
            self._current_log_dir = ""

    def stop_task(self):
        self._is_running = False
        if self._process and self._process.poll() is None:
            try:
                self._process.kill()
            except Exception:
                pass
        self._close_stdout_log()

    def _prepare_network_dataset(self, config):
        mode = str(config.get("train_mode", MODE_LOCAL) or MODE_LOCAL)
        if mode == MODE_LOCAL:
            return config

        source = str(config.get("net_dataset_source", "url_zip") or "url_zip")
        target_dir = str(config.get("net_dataset_dir", "")).strip() or AI_DATASET_DIR
        os.makedirs(target_dir, exist_ok=True)

        if source == "url_zip":
            dataset_url = str(config.get("net_dataset_url", "")).strip()
            if not dataset_url:
                raise RuntimeError("网络数据集URL为空。")
            out_dir = self._download_url_dataset(dataset_url, target_dir)
            self.log_update.emit(f"[dataset] 已下载并解压到: {out_dir}")
            self._auto_fill_dataset_paths(config, out_dir)
            return config

        if source.startswith("torchvision_"):
            tv_name = source.replace("torchvision_", "")
            out_dir = self._download_torchvision_dataset(tv_name, target_dir)
            self.log_update.emit(f"[dataset] torchvision 数据集已准备: {out_dir}")
            self._auto_fill_dataset_paths(config, out_dir)
            return config

        raise RuntimeError(f"不支持的数据集来源: {source}")

    def _build_task_log_dir(self, config):
        os.makedirs(AI_TB_LOGS_DIR, exist_ok=True)
        task_id = str(config.get("_task_id", "task")).strip() or "task"
        task_id = re.sub(r"[^0-9A-Za-z_\-]", "_", task_id)
        ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        log_dir = os.path.join(AI_TB_LOGS_DIR, f"{ts}_{task_id}")
        os.makedirs(log_dir, exist_ok=True)
        self._current_log_dir = log_dir
        return log_dir

    def _open_stdout_log(self, log_dir):
        self._close_stdout_log()
        try:
            os.makedirs(log_dir, exist_ok=True)
            self._stdout_log_fp = open(os.path.join(log_dir, "stdout.log"), "a", encoding="utf-8")
        except Exception:
            self._stdout_log_fp = None

    def _write_stdout_log(self, line):
        if not self._stdout_log_fp:
            return
        try:
            self._stdout_log_fp.write(str(line) + "\n")
            self._stdout_log_fp.flush()
        except Exception:
            pass

    def _close_stdout_log(self):
        if self._stdout_log_fp:
            try:
                self._stdout_log_fp.close()
            except Exception:
                pass
        self._stdout_log_fp = None

    def _auto_fill_dataset_paths(self, config, root_dir):
        root_dir = os.path.normpath(root_dir)
        train_candidate = None
        val_candidate = None
        test_candidate = None
        for base, dirs, _ in os.walk(root_dir):
            low = base.lower()
            if train_candidate is None and ("train" in low or "training" in low):
                train_candidate = base
            if val_candidate is None and ("val" in low or "valid" in low):
                val_candidate = base
            if test_candidate is None and "test" in low:
                test_candidate = base
        config["train_data"] = train_candidate or root_dir
        if not config.get("val_split_enabled", True):
            config["val_data"] = val_candidate or ""
        config["test_data"] = test_candidate or config.get("test_data", "")

    def _download_url_dataset(self, dataset_url, target_dir):
        self.status_update.emit("正在下载网络数据集...")
        parsed_name = dataset_url.split("?")[0].rstrip("/").split("/")[-1] or "dataset.zip"
        file_name = parsed_name if "." in parsed_name else f"{parsed_name}.zip"
        zip_path = os.path.join(target_dir, file_name)
        extract_dir = os.path.join(target_dir, os.path.splitext(file_name)[0])
        os.makedirs(extract_dir, exist_ok=True)

        with urllib.request.urlopen(dataset_url, timeout=60) as resp, open(zip_path, "wb") as out_f:
            total = int(resp.headers.get("Content-Length", "0") or "0")
            read = 0
            while True:
                chunk = resp.read(1024 * 128)
                if not chunk:
                    break
                out_f.write(chunk)
                read += len(chunk)
                if total > 0:
                    pct = int(read * 100 / total)
                    self.status_update.emit(f"下载数据集中...{pct}%")

        if zipfile.is_zipfile(zip_path):
            self.status_update.emit("正在解压数据集...")
            with zipfile.ZipFile(zip_path, "r") as zf:
                zf.extractall(extract_dir)
            try:
                os.remove(zip_path)
            except Exception:
                pass
            return extract_dir
        return target_dir

    def _download_torchvision_dataset(self, dataset_name, target_dir):
        self.status_update.emit(f"正在下载 torchvision 数据集: {dataset_name}")
        try:
            import torchvision.datasets as dsets
        except Exception as e:
            raise RuntimeError(f"未安装 torchvision，无法下载内置数据集: {e}")

        name_map = {
            "mnist": dsets.MNIST,
            "fashionmnist": dsets.FashionMNIST,
            "cifar10": dsets.CIFAR10,
            "cifar100": dsets.CIFAR100,
        }
        ds_cls = name_map.get(dataset_name.lower())
        if ds_cls is None:
            raise RuntimeError(f"不支持的 torchvision 数据集: {dataset_name}")

        ds_root = os.path.join(target_dir, f"torchvision_{dataset_name.lower()}")
        os.makedirs(ds_root, exist_ok=True)
        ds_cls(root=ds_root, train=True, download=True)
        try:
            ds_cls(root=ds_root, train=False, download=True)
        except TypeError:
            pass
        return ds_root

    def _write_temp_runtime_config(self, config):
        os.makedirs(AI_TRAINER_DIR, exist_ok=True)
        path = os.path.join(AI_TRAINER_DIR, "runtime_config.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(config, f, ensure_ascii=False, indent=2)
        return path

    @staticmethod
    def _build_common_args(config):
        args = []

        def put(name, value):
            if value is None or value == "":
                return
            args.extend([name, str(value)])

        put("--train-data", config.get("train_data"))
        if config.get("val_split_enabled"):
            put("--val-split", config.get("val_split_ratio"))
        else:
            put("--val-data", config.get("val_data"))
        put("--test-data", config.get("test_data"))
        put("--model", config.get("model_name"))
        put("--epochs", config.get("epochs"))
        put("--batch-size", config.get("batch_size"))
        put("--lr", config.get("learning_rate"))
        put("--optimizer", config.get("optimizer"))
        put("--scheduler", config.get("scheduler"))
        put("--workers", config.get("num_workers"))
        put("--seed", config.get("seed"))
        put("--train-mode", config.get("train_mode"))
        if config.get("mixed_precision"):
            args.append("--amp")
        if config.get("early_stop"):
            put("--early-stop-patience", config.get("early_stop_patience"))
        aug_list = config.get("augmentations", [])
        if aug_list:
            put("--aug", ",".join(aug_list))
        if str(config.get("train_mode", "")) == MODE_TRANSFER:
            put("--backbone", config.get("transfer_backbone"))
            put("--input-size", config.get("transfer_input_size"))
            put("--finetune-strategy", config.get("transfer_strategy"))
            if config.get("transfer_pretrained"):
                args.append("--pretrained")
            if config.get("transfer_freeze_backbone"):
                args.append("--freeze-backbone")
        return args

    def _parse_and_emit_metrics(self, line):
        text = str(line or "").strip()
        if not text:
            return

        # 格式1（常见完整行）:
        # Epoch 1: Train Loss: 0.1234, Train Acc: 98.12%, Test Loss: 0.2345, Test Acc: 97.31%
        p_full = re.search(
            r"Epoch\s*(\d+).*?Train\s*Loss[:=]\s*([0-9]*\.?[0-9]+).*?"
            r"Train\s*Acc[:=]\s*([0-9]*\.?[0-9]+)%?.*?"
            r"(?:Test|Val)\s*Loss[:=]\s*([0-9]*\.?[0-9]+).*?"
            r"(?:Test|Val)\s*Acc[:=]\s*([0-9]*\.?[0-9]+)%?",
            text,
            flags=re.I,
        )
        if p_full:
            epoch = int(p_full.group(1))
            payload = {
                "epoch": epoch,
                "train_loss": float(p_full.group(2)),
                "train_acc": float(p_full.group(3)),
                "val_loss": float(p_full.group(4)),
                "val_acc": float(p_full.group(5)),
            }
            self.metric_update.emit(payload)
            return

        # 格式2（用户要求的通用格式）:
        # Epoch: 3, Loss: 0.456, Acc: 87.65
        p_simple = re.search(
            r"Epoch[:=\s\[]*(\d+).*?Loss[:=\s\[]*([0-9]*\.?[0-9]+).*?Acc[:=\s\[]*([0-9]*\.?[0-9]+)",
            text,
            flags=re.I,
        )
        if not p_simple:
            return

        epoch = int(p_simple.group(1))
        loss = float(p_simple.group(2))
        acc = float(p_simple.group(3))
        acc = acc if acc > 1.0 else acc * 100.0

        is_val_line = bool(re.search(r"\b(val|valid|test)\b", text, flags=re.I))
        current = self._epoch_metrics.get(epoch, {})
        if is_val_line:
            current["val_loss"] = loss
            current["val_acc"] = acc
        else:
            current["train_loss"] = loss
            current["train_acc"] = acc
        current["epoch"] = epoch
        self._epoch_metrics[epoch] = current
        self.metric_update.emit(dict(current))


class ImageDropLabel(QLabel):
    file_dropped = pyqtSignal(str)

    def __init__(self, text="拖拽图片到此处，或点击下方按钮选择图片"):
        super().__init__(text)
        self.setAcceptDrops(True)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setMinimumHeight(120)
        self.setStyleSheet(
            "QLabel{border:1px dashed #C8CDD4; border-radius:8px; color:#666; background:#FAFBFC;}"
        )

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event):
        urls = event.mimeData().urls()
        for url in urls:
            path = url.toLocalFile()
            if path and os.path.isfile(path):
                self.file_dropped.emit(path)
                event.acceptProposedAction()
                return
        event.ignore()


class InferenceWorker(QObject):
    status_update = pyqtSignal(str)
    result_ready = pyqtSignal(dict)
    finished = pyqtSignal(str)

    def __init__(self):
        super().__init__()
        self._is_running = False

    @pyqtSlot(dict)
    def start_inference(self, config):
        if self._is_running:
            return
        self._is_running = True
        try:
            weight_path = str(config.get("weight_path", "")).strip()
            image_path = str(config.get("image_path", "")).strip()
            model_def_path = str(config.get("model_def_path", "")).strip()
            model_class_name = str(config.get("model_class_name", "Model")).strip() or "Model"
            input_size = int(config.get("input_size", 224) or 224)
            num_classes = int(config.get("num_classes", 1000) or 1000)
            labels_path = str(config.get("labels_path", "")).strip()

            if not weight_path or not os.path.isfile(weight_path):
                self.finished.emit("推理失败：权重文件无效。")
                return
            if not image_path or not os.path.isfile(image_path):
                self.finished.emit("推理失败：图片文件无效。")
                return
            if not model_def_path or not os.path.isfile(model_def_path):
                self.finished.emit("推理失败：请指定模型定义 Python 文件。")
                return

            try:
                import torch
                from PIL import Image
            except Exception as e:
                self.finished.emit(f"推理失败：缺少依赖 torch/Pillow：{e}")
                return

            self.status_update.emit("正在加载模型定义...")
            spec = importlib.util.spec_from_file_location("ai_infer_model_module", model_def_path)
            if spec is None or spec.loader is None:
                self.finished.emit("推理失败：模型定义文件无法加载。")
                return
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            model_cls = getattr(module, model_class_name, None)
            if model_cls is None:
                self.finished.emit(f"推理失败：未找到模型类 {model_class_name}。")
                return

            model = None
            for ctor in (
                lambda: model_cls(num_classes=num_classes),
                lambda: model_cls(num_classes),
                lambda: model_cls(),
            ):
                try:
                    model = ctor()
                    break
                except TypeError:
                    continue
            if model is None:
                self.finished.emit("推理失败：模型构造失败，请检查模型类构造参数。")
                return

            device = "cuda" if torch.cuda.is_available() else "cpu"
            model.to(device)

            self.status_update.emit("正在加载权重...")
            ckpt = torch.load(weight_path, map_location=device)
            state_dict = ckpt
            if isinstance(ckpt, dict):
                if "state_dict" in ckpt and isinstance(ckpt["state_dict"], dict):
                    state_dict = ckpt["state_dict"]
                elif "model_state_dict" in ckpt and isinstance(ckpt["model_state_dict"], dict):
                    state_dict = ckpt["model_state_dict"]
            try:
                model.load_state_dict(state_dict, strict=False)
            except Exception as e:
                self.finished.emit(f"推理失败：权重加载失败：{e}")
                return

            self.status_update.emit("正在执行推理...")
            image = Image.open(image_path).convert("RGB").resize((input_size, input_size))
            pixel_values = list(image.getdata())
            tensor = torch.tensor(pixel_values, dtype=torch.float32)
            tensor = tensor.view(input_size, input_size, 3).permute(2, 0, 1) / 255.0
            tensor = tensor.unsqueeze(0).to(device)

            model.eval()
            with torch.no_grad():
                logits = model(tensor)
                if isinstance(logits, (list, tuple)):
                    logits = logits[0]
                if getattr(logits, "ndim", 0) == 1:
                    logits = logits.unsqueeze(0)
                probs = torch.softmax(logits[0], dim=0)

            labels = self._load_labels(labels_path)
            top_k = min(3, int(probs.shape[0]))
            top_vals, top_idxs = torch.topk(probs, k=top_k)
            top_list = []
            for i in range(top_k):
                idx = int(top_idxs[i].item())
                prob = float(top_vals[i].item())
                label = labels[idx] if idx < len(labels) else f"class_{idx}"
                top_list.append({"index": idx, "label": label, "prob": prob})

            pred = top_list[0] if top_list else {"index": -1, "label": "N/A", "prob": 0.0}
            self.result_ready.emit(
                {
                    "pred_index": pred["index"],
                    "pred_label": pred["label"],
                    "confidence": float(pred["prob"]) * 100.0,
                    "top3": top_list,
                }
            )
            self.finished.emit("推理完成。")
        except Exception as e:
            self.finished.emit(f"推理失败：{e}")
        finally:
            self._is_running = False

    def stop_task(self):
        self._is_running = False

    @staticmethod
    def _load_labels(labels_path):
        if not labels_path or not os.path.isfile(labels_path):
            return []
        out = []
        try:
            with open(labels_path, "r", encoding="utf-8") as f:
                for line in f:
                    text = line.strip()
                    if text:
                        out.append(text)
        except Exception:
            return []
        return out


class ExportWorker(QObject):
    log_update = pyqtSignal(str)
    status_update = pyqtSignal(str)
    finished = pyqtSignal(dict)

    def __init__(self):
        super().__init__()
        self._is_running = False

    @pyqtSlot(dict)
    def start_export(self, config):
        if self._is_running:
            return
        self._is_running = True
        try:
            weight_path = str(config.get("weight_path", "")).strip()
            model_def_path = str(config.get("model_def_path", "")).strip()
            model_class_name = str(config.get("model_class_name", "Model")).strip() or "Model"
            input_shape_text = str(config.get("input_shape", "1,3,224,224")).strip()
            opset_version = int(config.get("opset_version", 13) or 13)
            output_path = str(config.get("output_path", "")).strip()

            if not weight_path or not os.path.isfile(weight_path):
                self.finished.emit({"ok": False, "message": "导出失败：权重文件无效。"})
                return
            if not model_def_path or not os.path.isfile(model_def_path):
                self.finished.emit({"ok": False, "message": "导出失败：模型定义文件无效。"})
                return
            self._ensure_running()

            try:
                import torch
            except Exception as e:
                self.finished.emit({"ok": False, "message": f"导出失败：缺少 torch 依赖：{e}"})
                return

            self.status_update.emit("正在加载模型定义...")
            spec = importlib.util.spec_from_file_location("ai_export_model_module", model_def_path)
            if spec is None or spec.loader is None:
                self.finished.emit({"ok": False, "message": "导出失败：模型定义文件无法加载。"})
                return
            self._ensure_running()
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            model_cls = getattr(module, model_class_name, None)
            if model_cls is None:
                self.finished.emit({"ok": False, "message": f"导出失败：未找到模型类 {model_class_name}。"})
                return

            model = None
            num_classes = int(config.get("num_classes", 1000) or 1000)
            for ctor in (
                lambda: model_cls(num_classes=num_classes),
                lambda: model_cls(num_classes),
                lambda: model_cls(),
            ):
                try:
                    model = ctor()
                    break
                except TypeError:
                    continue
            if model is None:
                self.finished.emit({"ok": False, "message": "导出失败：模型构造失败。"})
                return

            self.status_update.emit("正在加载权重...")
            self._ensure_running()
            ckpt = torch.load(weight_path, map_location="cpu")
            state_dict = ckpt
            if isinstance(ckpt, dict):
                if "state_dict" in ckpt and isinstance(ckpt["state_dict"], dict):
                    state_dict = ckpt["state_dict"]
                elif "model_state_dict" in ckpt and isinstance(ckpt["model_state_dict"], dict):
                    state_dict = ckpt["model_state_dict"]
            model.load_state_dict(state_dict, strict=False)
            model.eval()

            input_shape = self._parse_input_shape(input_shape_text)
            dummy_input = torch.randn(*input_shape)
            if not output_path:
                os.makedirs(os.path.join(AI_TRAINER_DIR, "exports"), exist_ok=True)
                stem = os.path.splitext(os.path.basename(weight_path))[0] or "model"
                ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
                output_path = os.path.join(AI_TRAINER_DIR, "exports", f"{stem}_{ts}.onnx")

            self.log_update.emit(f"[export] input_shape={input_shape}, opset={opset_version}")
            self.log_update.emit(f"[export] output={output_path}")
            self.status_update.emit("正在导出 ONNX...")
            self._ensure_running()
            torch.onnx.export(
                model,
                dummy_input,
                output_path,
                export_params=True,
                opset_version=opset_version,
                do_constant_folding=True,
                input_names=["input"],
                output_names=["output"],
            )

            try:
                self._ensure_running()
                import onnx

                onnx_model = onnx.load(output_path)
                onnx.checker.check_model(onnx_model)
                self.log_update.emit("[export] onnx.checker 校验通过")
            except Exception as e:
                self.log_update.emit(f"[export] onnx 校验跳过/失败: {e}")

            self._ensure_running()
            size_bytes = os.path.getsize(output_path) if os.path.isfile(output_path) else 0
            self.finished.emit(
                {
                    "ok": True,
                    "message": "模型导出完成。",
                    "output_path": output_path,
                    "size_bytes": int(size_bytes),
                }
            )
        except Exception as e:
            self.finished.emit({"ok": False, "message": f"导出失败：{e}"})
        finally:
            self._is_running = False

    @staticmethod
    def _parse_input_shape(text):
        parts = [p.strip() for p in str(text or "").replace("x", ",").split(",") if p.strip()]
        if len(parts) < 2:
            raise RuntimeError("Input Shape 格式错误，例如: 1,3,224,224")
        shape = tuple(int(v) for v in parts)
        if any(v <= 0 for v in shape):
            raise RuntimeError("Input Shape 必须是正整数。")
        return shape

    def stop_task(self):
        self._is_running = False

    def _ensure_running(self):
        if not self._is_running:
            raise RuntimeError("导出已停止。")


class OptunaWorker(QObject):
    log_update = pyqtSignal(str)
    status_update = pyqtSignal(str)
    finished = pyqtSignal(dict)

    def __init__(self):
        super().__init__()
        self._is_running = False
        self._process = None
        self._stdout_log_fp = None

    @pyqtSlot(dict)
    def start_search(self, config):
        if self._is_running:
            return
        self._is_running = True
        self._process = None
        try:
            if optuna is None:
                self.finished.emit({"ok": False, "message": "未安装 optuna，请先执行: pip install optuna"})
                return

            script_path = str(config.get("script_path", "")).strip()
            if not script_path or not os.path.isfile(script_path):
                self.finished.emit({"ok": False, "message": "训练脚本路径无效。"})
                return

            python_exe = str(config.get("python_exe", "")).strip() or sys.executable
            n_trials = max(1, int(config.get("optuna_n_trials", 20) or 20))
            lr_min, lr_max = self._parse_float_range(
                config.get("optuna_lr_range", ""),
                float(config.get("learning_rate", 0.0008) or 0.0008),
            )
            bs_min, bs_max = self._parse_int_range(
                config.get("optuna_batch_range", ""),
                int(config.get("batch_size", 128) or 128),
            )

            self.status_update.emit(f"Optuna 搜索开始，共 {n_trials} 次试验...")
            self.log_update.emit(
                f"[optuna] search_space: lr={lr_min}-{lr_max}, batch={bs_min}-{bs_max}, n_trials={n_trials}"
            )

            def objective(trial):
                if not self._is_running:
                    raise RuntimeError("搜索已停止")
                lr = trial.suggest_float("learning_rate", lr_min, lr_max, log=(lr_min > 0 and lr_max / lr_min >= 10))
                batch_size = trial.suggest_int("batch_size", bs_min, bs_max)
                trial_cfg = dict(config)
                trial_cfg["learning_rate"] = float(lr)
                trial_cfg["batch_size"] = int(batch_size)
                trial_cfg["optuna_enabled"] = False
                trial_cfg["_trial_tag"] = f"optuna_trial_{trial.number + 1}"
                self.log_update.emit(
                    f"[optuna] Trial {trial.number + 1}/{n_trials} params: lr={lr:.8f}, batch={batch_size}"
                )
                score = self._run_one_trial(python_exe, script_path, trial_cfg)
                self.log_update.emit(f"[optuna] Trial {trial.number + 1} result: val_acc={score:.4f}")
                return score

            study = optuna.create_study(direction="maximize")
            study.optimize(objective, n_trials=n_trials)
            best_trial = study.best_trial
            payload = {
                "ok": True,
                "message": "超参数搜索完成。",
                "best_value": float(best_trial.value),
                "best_params": dict(best_trial.params),
                "n_trials": len(study.trials),
            }
            self.finished.emit(payload)
        except Exception as e:
            self.finished.emit({"ok": False, "message": f"超参数搜索失败: {e}"})
        finally:
            self._is_running = False
            self._process = None
            self._close_stdout_log()

    def stop_task(self):
        self._is_running = False
        if self._process and self._process.poll() is None:
            try:
                self._process.kill()
            except Exception:
                pass
        self._close_stdout_log()

    def _run_one_trial(self, python_exe, script_path, config):
        runtime_config = dict(config)
        trial_tag = str(runtime_config.get("_trial_tag", "optuna"))
        trial_tag = re.sub(r"[^0-9A-Za-z_\-]", "_", trial_tag)
        ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        log_dir = os.path.join(AI_TB_LOGS_DIR, f"{ts}_{trial_tag}")
        os.makedirs(log_dir, exist_ok=True)
        runtime_config["log_dir"] = log_dir
        os.makedirs(AI_TRAINER_DIR, exist_ok=True)
        config_path = os.path.join(AI_TRAINER_DIR, "runtime_config_optuna.json")
        with open(config_path, "w", encoding="utf-8") as f:
            json.dump(runtime_config, f, ensure_ascii=False, indent=2)

        command = [python_exe, script_path]
        if bool(runtime_config.get("pass_common_args", False)):
            command.extend(AITrainerWorker._build_common_args(runtime_config))
        command.extend(["--log-dir", log_dir])
        extra_args = str(runtime_config.get("extra_args", "")).strip()
        if extra_args:
            command.extend(extra_args.split())

        env = os.environ.copy()
        env["AI_TRAINER_CONFIG"] = config_path
        env["PYTHONUNBUFFERED"] = "1"
        selected_device = str(runtime_config.get("device_selection", "cpu")).strip().lower()
        if selected_device == "cpu":
            env["CUDA_VISIBLE_DEVICES"] = ""
        elif selected_device.startswith("gpu:"):
            gpu_idx = selected_device.split(":", 1)[1].strip()
            if gpu_idx.isdigit():
                env["CUDA_VISIBLE_DEVICES"] = gpu_idx

        creation_flags = 0
        if os.name == "nt" and hasattr(subprocess, "CREATE_NO_WINDOW"):
            creation_flags = subprocess.CREATE_NO_WINDOW
        self._open_stdout_log(log_dir)
        try:
            self._process = subprocess.Popen(
                command,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
                universal_newlines=True,
                env=env,
                creationflags=creation_flags,
            )

            best_seen = None
            while self._is_running and self._process and self._process.poll() is None:
                line = self._process.stdout.readline()
                if not line:
                    time.sleep(0.05)
                    continue
                clean_line = line.rstrip("\n")
                self.log_update.emit(clean_line)
                self._write_stdout_log(clean_line)
                metric = self._extract_val_acc(clean_line)
                if metric is not None:
                    best_seen = metric

            if self._process and self._process.poll() is None and not self._is_running:
                self._process.kill()
                raise RuntimeError("超参搜索已停止。")

            code = self._process.returncode if self._process else -1
            if code != 0:
                raise RuntimeError(f"训练子进程退出码: {code}")
            if best_seen is None:
                raise RuntimeError("未从训练日志中解析到 Val/Test Acc。")
            return float(best_seen)
        finally:
            self._close_stdout_log()

    @staticmethod
    def _extract_val_acc(line):
        text = str(line or "").strip()
        if not text:
            return None
        patterns = [
            r"(?:Val|Valid|Validation|Test)\s*Acc(?:uracy)?[:=]\s*([0-9]*\.?[0-9]+)%?",
            r"val[_\s-]*acc(?:uracy)?[:=]\s*([0-9]*\.?[0-9]+)",
        ]
        for p in patterns:
            m = re.search(p, text, flags=re.I)
            if not m:
                continue
            val = float(m.group(1))
            return val if val > 1.0 else val * 100.0
        return None

    @staticmethod
    def _parse_float_range(text, default):
        raw = str(text or "").strip()
        if "-" not in raw:
            return float(default), float(default)
        left, right = [x.strip() for x in raw.split("-", 1)]
        low = float(left)
        high = float(right)
        if low <= 0 or high <= 0 or high < low:
            raise RuntimeError("学习率范围格式错误，应为正数且最小值<=最大值，例如 0.0001-0.01")
        return low, high

    @staticmethod
    def _parse_int_range(text, default):
        raw = str(text or "").strip()
        if "-" not in raw:
            v = int(default)
            return v, v
        left, right = [x.strip() for x in raw.split("-", 1)]
        low = int(left)
        high = int(right)
        if low <= 0 or high <= 0 or high < low:
            raise RuntimeError("Batch 范围格式错误，应为正整数且最小值<=最大值，例如 32-256")
        return low, high

    def _open_stdout_log(self, log_dir):
        self._close_stdout_log()
        try:
            self._stdout_log_fp = open(os.path.join(log_dir, "stdout.log"), "a", encoding="utf-8")
        except Exception:
            self._stdout_log_fp = None

    def _write_stdout_log(self, line):
        if not self._stdout_log_fp:
            return
        try:
            self._stdout_log_fp.write(str(line) + "\n")
            self._stdout_log_fp.flush()
        except Exception:
            pass

    def _close_stdout_log(self):
        if self._stdout_log_fp:
            try:
                self._stdout_log_fp.close()
            except Exception:
                pass
        self._stdout_log_fp = None


class ComparisonScanWorker(QObject):
    finished = pyqtSignal(list)
    status_update = pyqtSignal(str)
    _P_ACC = re.compile(r"(?:val|valid|validation|test)\s*acc(?:uracy)?[:=]\s*([0-9]*\.?[0-9]+)%?", re.I)
    _P_LOSS = re.compile(r"(?:train\s*)?loss[:=]\s*([0-9]*\.?[0-9]+)", re.I)
    _P_LR = re.compile(r"(?:^|\s)--lr\s+([0-9]*\.?[0-9]+(?:e-?\d+)?)", re.I)
    _P_BATCH = re.compile(r"(?:^|\s)--batch-size\s+(\d+)", re.I)

    def __init__(self):
        super().__init__()
        self._is_running = False
        self._run_cache = {}
        self._stdout_cache = {}
        self._tfevents_cache = {}
        self._exports_cache = {"signature": None, "rows": []}
        self._event_acc_cls = None
        self._event_acc_checked = False

    @pyqtSlot()
    def scan(self):
        if self._is_running:
            return
        self._is_running = True
        rows = []
        try:
            os.makedirs(AI_TB_LOGS_DIR, exist_ok=True)
            dirs = []
            try:
                with os.scandir(AI_TB_LOGS_DIR) as it:
                    for entry in it:
                        if entry.is_dir():
                            dirs.append((entry.name, entry.path))
            except Exception:
                pass
            dirs.sort(key=lambda x: x[0], reverse=True)
            total = len(dirs)
            seen_run_ids = set()
            for idx, (run_id, run_dir) in enumerate(dirs, 1):
                if not self._is_running:
                    break
                seen_run_ids.add(run_id)
                self.status_update.emit(f"扫描实验数据 {idx}/{total}: {run_id}")
                sig = self._build_run_signature(run_dir)
                cached = self._run_cache.get(run_id)
                if cached and cached.get("signature") == sig:
                    row = self._clone_row(cached.get("row"))
                else:
                    row = self._parse_run(run_id, run_dir)
                    self._run_cache[run_id] = {"signature": sig, "row": self._clone_row(row)}
                rows.append(row)

            # 清理已不存在目录的缓存，避免长期膨胀
            if seen_run_ids:
                for old_run_id in list(self._run_cache.keys()):
                    if old_run_id not in seen_run_ids:
                        self._run_cache.pop(old_run_id, None)

            rows.extend(self._parse_exports_rows())
        except Exception:
            pass
        finally:
            self._is_running = False
            self.finished.emit(rows)

    @pyqtSlot()
    def stop(self):
        self._is_running = False

    def _parse_run(self, run_id, run_dir):
        best_val_acc = None
        final_train_loss = None
        learning_rate = None
        batch_size = None
        status = "未知"

        stdout_path = os.path.join(run_dir, "stdout.log")
        if os.path.isfile(stdout_path):
            best_val_acc, final_train_loss, learning_rate, batch_size, status = self._parse_stdout_log(stdout_path)

        # tfevents 读取开销较大，仅在 stdout 缺失关键指标时回退读取
        if best_val_acc is None or final_train_loss is None:
            tb_best_acc, tb_final_loss = self._parse_tfevents(run_dir)
            if tb_best_acc is not None:
                best_val_acc = tb_best_acc
            if tb_final_loss is not None:
                final_train_loss = tb_final_loss

        duration_seconds = self._estimate_duration_seconds(run_id, run_dir)
        total_hours = duration_seconds / 3600.0 if duration_seconds is not None else None
        model_files = self._scan_model_files(run_dir)
        return {
            "run_id": run_id,
            "best_val_acc": best_val_acc,
            "final_train_loss": final_train_loss,
            "learning_rate": learning_rate,
            "batch_size": batch_size,
            "total_hours": total_hours,
            "status": status,
            "run_dir": run_dir,
            "model_files": model_files,
        }

    def _parse_exports_rows(self):
        exports_dir = os.path.join(AI_TRAINER_DIR, "exports")
        if not os.path.isdir(exports_dir):
            self._exports_cache = {"signature": None, "rows": []}
            return []

        sig = self._build_exports_signature(exports_dir)
        cached_sig = self._exports_cache.get("signature")
        cached_rows = self._exports_cache.get("rows", [])
        if sig == cached_sig:
            return self._clone_rows(cached_rows)

        rows = []
        try:
            entries = []
            with os.scandir(exports_dir) as it:
                for entry in it:
                    if entry.is_file():
                        entries.append(entry)
            entries.sort(key=lambda e: e.name.lower())
        except Exception:
            entries = []

        for entry in entries:
            name = entry.name
            path = entry.path
            low = name.lower()
            if not (low.endswith(".onnx") or low.endswith(".pth") or low.endswith(".pt")):
                continue
            try:
                st = entry.stat()
                size_bytes = int(st.st_size)
                ctime = float(st.st_ctime)
            except Exception:
                size_bytes = 0
                ctime = 0
            rows.append(
                {
                    "run_id": f"export::{os.path.splitext(name)[0]}",
                    "best_val_acc": None,
                    "final_train_loss": None,
                    "learning_rate": None,
                    "batch_size": None,
                    "total_hours": None,
                    "status": "导出",
                    "run_dir": exports_dir,
                    "model_files": [
                        {
                            "path": path,
                            "name": name,
                            "ext": os.path.splitext(name)[1].lower(),
                            "size_bytes": size_bytes,
                            "ctime": ctime,
                        }
                    ],
                }
            )
        self._exports_cache = {"signature": sig, "rows": self._clone_rows(rows)}
        return rows

    def _scan_model_files(self, root_dir):
        out = []
        try:
            stack = [root_dir]
            while stack:
                current = stack.pop()
                try:
                    with os.scandir(current) as it:
                        for entry in it:
                            if entry.is_dir(follow_symlinks=False):
                                stack.append(entry.path)
                                continue
                            if not entry.is_file(follow_symlinks=False):
                                continue
                            name = entry.name
                            low = name.lower()
                            if not (low.endswith(".onnx") or low.endswith(".pth") or low.endswith(".pt")):
                                continue
                            try:
                                st = entry.stat()
                                size_bytes = int(st.st_size)
                                ctime = float(st.st_ctime)
                            except Exception:
                                size_bytes = 0
                                ctime = 0
                            out.append(
                                {
                                    "path": entry.path,
                                    "name": name,
                                    "ext": os.path.splitext(name)[1].lower(),
                                    "size_bytes": size_bytes,
                                    "ctime": ctime,
                                }
                            )
                except Exception:
                    continue
        except Exception:
            pass
        return out

    def _parse_stdout_log(self, stdout_path):
        try:
            st = os.stat(stdout_path)
            sig = (int(st.st_size), int(st.st_mtime))
        except Exception:
            sig = None
        if sig is not None:
            cached = self._stdout_cache.get(stdout_path)
            if cached and cached.get("sig") == sig:
                return cached.get("result", (None, None, None, None, "失败"))

        best_val_acc = None
        final_train_loss = None
        learning_rate = None
        batch_size = None
        status = "失败"

        try:
            with open(stdout_path, "r", encoding="utf-8", errors="ignore") as f:
                for line in f:
                    text = line.strip()
                    if not text:
                        continue
                    m_acc = self._P_ACC.search(text)
                    if m_acc:
                        val = float(m_acc.group(1))
                        val = val if val > 1.0 else val * 100.0
                        if best_val_acc is None or val > best_val_acc:
                            best_val_acc = val
                    m_loss = self._P_LOSS.search(text)
                    if m_loss:
                        final_train_loss = float(m_loss.group(1))
                    if learning_rate is None:
                        m_lr = self._P_LR.search(text)
                        if m_lr:
                            learning_rate = float(m_lr.group(1))
                    if batch_size is None:
                        m_bs = self._P_BATCH.search(text)
                        if m_bs:
                            batch_size = int(m_bs.group(1))
                    if "训练任务完成" in text:
                        status = "完成"
                    if "训练进程退出码" in text or "训练失败" in text:
                        status = "失败"
        except Exception:
            pass
        result = (best_val_acc, final_train_loss, learning_rate, batch_size, status)
        if sig is not None:
            self._stdout_cache[stdout_path] = {"sig": sig, "result": result}
        return result

    def _parse_tfevents(self, run_dir):
        event_acc_cls = self._get_event_accumulator_cls()
        if event_acc_cls is None:
            return None, None
        event_sig = self._build_tfevents_signature(run_dir)
        if event_sig is None:
            return None, None
        cached = self._tfevents_cache.get(run_dir)
        if cached and cached.get("sig") == event_sig:
            return cached.get("result", (None, None))

        event_files = [name for name, _, _ in event_sig]
        if not event_files:
            return None, None
        try:
            ea = event_acc_cls(run_dir)
            ea.Reload()
        except Exception:
            return None, None

        best_acc = None
        final_loss = None
        tags = ea.Tags().get("scalars", [])
        for key in tags:
            low = key.lower()
            if best_acc is None and ("val" in low or "valid" in low or "test" in low) and "acc" in low:
                events = ea.Scalars(key)
                if events:
                    vals = [float(e.value) for e in events]
                    cand = max(vals)
                    cand = cand if cand > 1.0 else cand * 100.0
                    best_acc = cand
            if ("train" in low and "loss" in low) or low == "loss":
                events = ea.Scalars(key)
                if events:
                    final_loss = float(events[-1].value)
        result = (best_acc, final_loss)
        self._tfevents_cache[run_dir] = {"sig": event_sig, "result": result}
        return result

    def _estimate_duration_seconds(self, run_id, run_dir):
        start_time = None
        m = re.match(r"(\d{8}_\d{6})_", run_id)
        if m:
            try:
                start_time = datetime.datetime.strptime(m.group(1), "%Y%m%d_%H%M%S").timestamp()
            except Exception:
                start_time = None
        if start_time is None:
            try:
                start_time = os.path.getctime(run_dir)
            except Exception:
                return None
        end_time = max(start_time, self._latest_mtime_recursive(run_dir))
        if end_time < start_time:
            return None
        return end_time - start_time

    @staticmethod
    def _clone_row(row):
        if not isinstance(row, dict):
            return {}
        out = dict(row)
        files = row.get("model_files", [])
        out["model_files"] = [dict(f) for f in files if isinstance(f, dict)]
        return out

    def _clone_rows(self, rows):
        return [self._clone_row(r) for r in rows if isinstance(r, dict)]

    @staticmethod
    def _latest_mtime_recursive(root_dir):
        latest = 0.0
        stack = [root_dir]
        while stack:
            current = stack.pop()
            try:
                with os.scandir(current) as it:
                    for entry in it:
                        try:
                            st = entry.stat(follow_symlinks=False)
                        except Exception:
                            continue
                        mt = float(st.st_mtime)
                        if mt > latest:
                            latest = mt
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(entry.path)
            except Exception:
                continue
        return latest

    @staticmethod
    def _safe_stat_signature(path):
        try:
            st = os.stat(path)
            return int(st.st_size), int(st.st_mtime)
        except Exception:
            return None

    def _build_run_signature(self, run_dir):
        dir_sig = self._safe_stat_signature(run_dir)
        stdout_sig = self._safe_stat_signature(os.path.join(run_dir, "stdout.log"))
        event_sig = self._build_tfevents_signature(run_dir)
        return dir_sig, stdout_sig, event_sig

    @staticmethod
    def _build_exports_signature(exports_dir):
        sig = []
        try:
            with os.scandir(exports_dir) as it:
                for entry in it:
                    if not entry.is_file():
                        continue
                    low = entry.name.lower()
                    if not (low.endswith(".onnx") or low.endswith(".pth") or low.endswith(".pt")):
                        continue
                    try:
                        st = entry.stat()
                        sig.append((entry.name, int(st.st_size), int(st.st_mtime)))
                    except Exception:
                        sig.append((entry.name, 0, 0))
        except Exception:
            return ()
        sig.sort()
        return tuple(sig)

    @staticmethod
    def _build_tfevents_signature(run_dir):
        sig = []
        try:
            with os.scandir(run_dir) as it:
                for entry in it:
                    if not entry.is_file():
                        continue
                    if not entry.name.startswith("events.out.tfevents"):
                        continue
                    try:
                        st = entry.stat()
                        sig.append((entry.name, int(st.st_size), int(st.st_mtime)))
                    except Exception:
                        sig.append((entry.name, 0, 0))
        except Exception:
            return None
        sig.sort()
        return tuple(sig)

    def _get_event_accumulator_cls(self):
        if self._event_acc_checked:
            return self._event_acc_cls
        self._event_acc_checked = True
        try:
            from tensorboard.backend.event_processing import event_accumulator

            self._event_acc_cls = event_accumulator.EventAccumulator
        except Exception:
            self._event_acc_cls = None
        return self._event_acc_cls


class TaskQueueManager(QObject):
    queue_updated = pyqtSignal()

    STATUS_WAITING = "等待"
    STATUS_RUNNING = "进行中"
    STATUS_DONE = "完成"
    STATUS_FAILED = "失败"

    def __init__(self):
        super().__init__()
        self.tasks = []
        self._id_seed = 1

    def add_task(self, config, summary):
        task = {
            "id": self._id_seed,
            "config": dict(config),
            "summary": str(summary),
            "status": self.STATUS_WAITING,
            "message": "",
        }
        self._id_seed += 1
        self.tasks.append(task)
        self.queue_updated.emit()
        return task["id"]

    def clear(self):
        self.tasks.clear()
        self.queue_updated.emit()

    def set_status(self, task_id, status, message=""):
        for task in self.tasks:
            if task["id"] == task_id:
                task["status"] = status
                task["message"] = message
                self.queue_updated.emit()
                return

    def next_waiting_task(self):
        for task in self.tasks:
            if task["status"] == self.STATUS_WAITING:
                return task
        return None


class FeatureAITrainerWidget(QWidget):
    feature_name = "AI训练前端"
    trigger_train = pyqtSignal(dict)
    trigger_infer = pyqtSignal(dict)
    trigger_optuna = pyqtSignal(dict)
    trigger_export = pyqtSignal(dict)
    trigger_compare_scan = pyqtSignal()
    trigger_train_stop = pyqtSignal()
    trigger_infer_stop = pyqtSignal()
    trigger_optuna_stop = pyqtSignal()
    trigger_export_stop = pyqtSignal()
    trigger_compare_stop = pyqtSignal()

    def __init__(self):
        super().__init__()
        self._pg = None
        self._plot_ready = False
        self._epochs = []
        self._train_loss = []
        self._val_loss = []
        self._train_acc = []
        self._val_acc = []
        self._epoch_index = {}
        self.queue_manager = TaskQueueManager()
        self.queue_manager.queue_updated.connect(self._refresh_queue_table)
        self._running_task_id = None
        self._queue_running = False
        self._queue_stop_requested = False
        self._inference_image_path = ""
        self._detected_gpus = self._detect_gpus()
        self._hw_timer = None
        self._tb_process = None
        self._tb_port = None
        self._comparison_scan_thread = None
        self._comparison_scan_worker = None
        self._comparison_scan_in_progress = False
        self._comparison_rows = []
        self._setup_ui()
        self._setup_worker_thread()
        self._setup_inference_worker_thread()
        self._setup_optuna_worker_thread()
        self._setup_export_worker_thread()
        self._setup_comparison_worker_thread()
        self._setup_hardware_monitor()
        self.destroyed.connect(lambda *_: self._stop_tensorboard_process())
        self._load_last_config()

    def hideEvent(self, event):
        super().hideEvent(event)
        self.trigger_train_stop.emit()
        self.trigger_infer_stop.emit()
        self.trigger_optuna_stop.emit()
        self.trigger_export_stop.emit()
        self.trigger_compare_stop.emit()
        if self._hw_timer is not None:
            self._hw_timer.stop()
        self._comparison_scan_in_progress = False

    def closeEvent(self, event):
        self._stop_comparison_scan(teardown=True)
        self._stop_tensorboard_process()
        if self._comparison_scan_thread is not None and self._comparison_scan_thread.isRunning():
            event.ignore()
            QTimer.singleShot(150, self.close)
            return
        super().closeEvent(event)

    def _setup_worker_thread(self):
        self.worker = AITrainerWorker()
        self.thread = QThread()
        self.worker.moveToThread(self.thread)
        self.worker.log_update.connect(self._append_log)
        self.worker.status_update.connect(self._set_status)
        self.worker.metric_update.connect(self._on_metric_update)
        self.worker.finished.connect(self._on_train_finished)
        self.trigger_train.connect(self.worker.start_new_task)
        self.trigger_train_stop.connect(self.worker.stop_task)
        self.thread.finished.connect(self.thread.deleteLater)
        self.destroyed.connect(self.thread.quit)
        self.thread.start()

    def _setup_inference_worker_thread(self):
        self.infer_worker = InferenceWorker()
        self.infer_thread = QThread()
        self.infer_worker.moveToThread(self.infer_thread)
        self.infer_worker.status_update.connect(self._set_status)
        self.infer_worker.result_ready.connect(self._on_infer_result)
        self.infer_worker.finished.connect(self._on_infer_finished)
        self.trigger_infer.connect(self.infer_worker.start_inference)
        self.trigger_infer_stop.connect(self.infer_worker.stop_task)
        self.infer_thread.finished.connect(self.infer_thread.deleteLater)
        self.destroyed.connect(self.infer_thread.quit)
        self.infer_thread.start()

    def _setup_optuna_worker_thread(self):
        self.optuna_worker = OptunaWorker()
        self.optuna_thread = QThread()
        self.optuna_worker.moveToThread(self.optuna_thread)
        self.optuna_worker.log_update.connect(self._append_log)
        self.optuna_worker.status_update.connect(self._set_status)
        self.optuna_worker.finished.connect(self._on_optuna_finished)
        self.trigger_optuna.connect(self.optuna_worker.start_search)
        self.trigger_optuna_stop.connect(self.optuna_worker.stop_task)
        self.optuna_thread.finished.connect(self.optuna_thread.deleteLater)
        self.destroyed.connect(self.optuna_thread.quit)
        self.optuna_thread.start()

    def _setup_export_worker_thread(self):
        self.export_worker = ExportWorker()
        self.export_thread = QThread()
        self.export_worker.moveToThread(self.export_thread)
        self.export_worker.log_update.connect(self._append_export_log)
        self.export_worker.status_update.connect(self._set_status)
        self.export_worker.finished.connect(self._on_export_finished)
        self.trigger_export.connect(self.export_worker.start_export)
        self.trigger_export_stop.connect(self.export_worker.stop_task)
        self.export_thread.finished.connect(self.export_thread.deleteLater)
        self.destroyed.connect(self.export_thread.quit)
        self.export_thread.start()

    def _setup_comparison_worker_thread(self):
        self._comparison_scan_worker = ComparisonScanWorker()
        self._comparison_scan_thread = QThread()
        self._comparison_scan_worker.moveToThread(self._comparison_scan_thread)
        self._comparison_scan_worker.status_update.connect(self._set_status)
        self._comparison_scan_worker.finished.connect(self._on_comparison_scan_finished)
        self.trigger_compare_scan.connect(self._comparison_scan_worker.scan)
        self.trigger_compare_stop.connect(self._comparison_scan_worker.stop)
        self._comparison_scan_thread.finished.connect(self._comparison_scan_thread.deleteLater)
        self._comparison_scan_thread.finished.connect(self._on_comparison_scan_thread_finished)
        self.destroyed.connect(self._comparison_scan_thread.quit)
        self._comparison_scan_thread.start()

    def _detect_gpus(self):
        gpus = []
        try:
            result = subprocess.run(
                [
                    "nvidia-smi",
                    "--query-gpu=index,name,memory.total",
                    "--format=csv,noheader",
                ],
                capture_output=True,
                text=True,
                timeout=2,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
            )
            if result.returncode == 0:
                for line in (result.stdout or "").splitlines():
                    parts = [p.strip() for p in line.split(",")]
                    if len(parts) >= 3 and parts[0].isdigit():
                        gpus.append(
                            {
                                "index": int(parts[0]),
                                "name": parts[1],
                                "memory_total": parts[2],
                            }
                        )
        except Exception:
            pass
        # 避免在界面初始化阶段导入 torch：
        # 某些环境下 torch/CUDA 动态库冲突会导致解释器级崩溃（无法被 Python try/except 捕获）。
        # GPU 列表优先使用 nvidia-smi；若不可用则退化为仅显示 CPU。
        return gpus

    def _setup_hardware_monitor(self):
        self._hw_timer = QTimer(self)
        self._hw_timer.setInterval(1000)
        self._hw_timer.timeout.connect(self._refresh_hardware_usage)
        self._refresh_hardware_usage()
        self._hw_timer.start()

    def _query_gpu_mem_percent(self):
        device_key = self.device_combo.currentData() if hasattr(self, "device_combo") else "cpu"
        device_key = str(device_key or "cpu")
        if not device_key.startswith("gpu:"):
            return None
        idx = device_key.split(":", 1)[1].strip()
        if not idx.isdigit():
            return None
        try:
            result = subprocess.run(
                [
                    "nvidia-smi",
                    f"--id={idx}",
                    "--query-gpu=memory.used,memory.total",
                    "--format=csv,noheader,nounits",
                ],
                capture_output=True,
                text=True,
                timeout=2,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
            )
            if result.returncode != 0:
                return None
            line = (result.stdout or "").strip().splitlines()
            if not line:
                return None
            used_str, total_str = [x.strip() for x in line[0].split(",")[:2]]
            used = float(used_str)
            total = float(total_str)
            if total <= 0:
                return None
            return max(0.0, min(100.0, used * 100.0 / total))
        except Exception:
            return None

    def _refresh_hardware_usage(self):
        if not (hasattr(self, "cpu_bar") and hasattr(self, "mem_bar") and hasattr(self, "gpu_bar")):
            return
        cpu_percent = 0.0
        mem_percent = 0.0
        if psutil is not None:
            try:
                cpu_percent = float(psutil.cpu_percent(interval=None))
                mem_percent = float(psutil.virtual_memory().percent)
            except Exception:
                pass
        self.cpu_bar.setValue(int(max(0.0, min(100.0, cpu_percent))))
        self.mem_bar.setValue(int(max(0.0, min(100.0, mem_percent))))
        self.cpu_bar.setFormat(f"CPU {cpu_percent:.1f}%")
        self.mem_bar.setFormat(f"内存 {mem_percent:.1f}%")

        gpu_percent = self._query_gpu_mem_percent()
        if gpu_percent is None:
            self.gpu_bar.setValue(0)
            self.gpu_bar.setFormat("显存 N/A")
        else:
            self.gpu_bar.setValue(int(gpu_percent))
            self.gpu_bar.setFormat(f"显存 {gpu_percent:.1f}%")

    def _refresh_tensorboard_log_dirs(self):
        if not hasattr(self, "tb_logdir_combo"):
            return
        current = self.tb_logdir_combo.currentData()
        self.tb_logdir_combo.blockSignals(True)
        self.tb_logdir_combo.clear()
        os.makedirs(AI_TB_LOGS_DIR, exist_ok=True)
        self.tb_logdir_combo.addItem("全部日志", AI_TB_LOGS_DIR)
        entries = []
        try:
            for name in os.listdir(AI_TB_LOGS_DIR):
                path = os.path.join(AI_TB_LOGS_DIR, name)
                if os.path.isdir(path):
                    entries.append((os.path.getmtime(path), name, path))
        except Exception:
            entries = []
        entries.sort(reverse=True)
        for _, name, path in entries:
            self.tb_logdir_combo.addItem(name, path)
        if current:
            for i in range(self.tb_logdir_combo.count()):
                if self.tb_logdir_combo.itemData(i) == current:
                    self.tb_logdir_combo.setCurrentIndex(i)
                    break
        self.tb_logdir_combo.blockSignals(False)

    @staticmethod
    def _is_port_in_use(port):
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                s.settimeout(0.3)
                return s.connect_ex(("127.0.0.1", int(port))) == 0
        except Exception:
            return False

    def _pick_tensorboard_port(self, start_port=6006, max_tries=20):
        for p in range(start_port, start_port + max_tries):
            if not self._is_port_in_use(p):
                return p
        raise RuntimeError("找不到可用端口（6006-6025）。")

    def _stop_tensorboard_process(self):
        if self._tb_process and self._tb_process.poll() is None:
            try:
                self._tb_process.terminate()
                if self._tb_process.poll() is None:
                    self._tb_process.kill()
            except Exception:
                try:
                    self._tb_process.kill()
                except Exception:
                    pass
        self._tb_process = None
        self._tb_port = None

    def _start_tensorboard(self, logdir_override=None):
        self._refresh_tensorboard_log_dirs()
        logdir = logdir_override if logdir_override else (self.tb_logdir_combo.currentData() if hasattr(self, "tb_logdir_combo") else AI_TB_LOGS_DIR)
        logdir = str(logdir or AI_TB_LOGS_DIR)
        if not os.path.isdir(logdir):
            QMessageBox.warning(self, "TensorBoard", "日志目录不存在。")
            return

        if logdir_override and self._tb_process and self._tb_process.poll() is None:
            self._stop_tensorboard_process()

        if self._tb_process and self._tb_process.poll() is None and self._tb_port:
            url = QUrl(f"http://127.0.0.1:{self._tb_port}")
            QDesktopServices.openUrl(url)
            self._set_status(f"TensorBoard 已在端口 {self._tb_port} 运行。")
            return

        try:
            port = self._pick_tensorboard_port(6006, 20)
        except Exception as e:
            QMessageBox.warning(self, "TensorBoard", str(e))
            return

        cmd = [sys.executable, "-m", "tensorboard.main", "--logdir", logdir, "--port", str(port)]
        creation_flags = 0
        if os.name == "nt" and hasattr(subprocess, "CREATE_NO_WINDOW"):
            creation_flags = subprocess.CREATE_NO_WINDOW
        try:
            self._tb_process = subprocess.Popen(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=creation_flags,
            )
            self._tb_port = port
            self._set_status(f"TensorBoard 启动中（端口 {port}）...")
            QTimer.singleShot(1000, lambda p=port: self._finalize_tensorboard_start(p))
        except Exception as e:
            self._stop_tensorboard_process()
            QMessageBox.warning(self, "TensorBoard", f"启动失败: {e}")

    def _finalize_tensorboard_start(self, port):
        if not self._tb_process or self._tb_port != port:
            return
        if self._tb_process.poll() is not None:
            self._stop_tensorboard_process()
            QMessageBox.warning(self, "TensorBoard", "启动失败，请检查是否已安装 tensorboard。")
            return
        url = QUrl(f"http://127.0.0.1:{port}")
        QDesktopServices.openUrl(url)
        self._set_status(f"TensorBoard 已启动: {url.toString()}")

    def _setup_ui(self):
        main = QVBoxLayout(self)
        main.setContentsMargins(24, 24, 24, 24)
        main.setSpacing(14)

        head = QFrame()
        head.setStyleSheet("QFrame{background:white;border:1px solid #EAEAEA;border-radius:10px;} QLabel{border:none;}")
        hlay = QVBoxLayout(head)
        t = QLabel(self.feature_name)
        t.setStyleSheet("font-size:20px;font-weight:bold;color:#333;")
        d = QLabel("可视化配置数据集、验证集策略、测试集、增强与训练参数，支持一键启动与日志查看。")
        d.setStyleSheet("font-size:13px;color:#666;")
        hlay.addWidget(t)
        hlay.addWidget(d)
        main.addWidget(head)

        cfg = QFrame()
        cfg.setStyleSheet(
            """
            QFrame{background:white;border:1px solid #EAEAEA;border-radius:10px;}
            QLabel{border:none;color:#444;font-weight:bold;}
            QLineEdit,QSpinBox,QDoubleSpinBox,QComboBox,QTextEdit{
                border:1px solid #ddd;border-radius:6px;background:#fafafa;padding:6px 8px;
            }
            """
        )
        c = QVBoxLayout(cfg)
        c.setContentsMargins(16, 16, 16, 16)
        c.setSpacing(10)

        row_script = QHBoxLayout()
        row_script.addWidget(QLabel("训练脚本:"))
        self.script_edit = QLineEdit()
        self.script_edit.setPlaceholderText(r"例如: E:\etif1\Documents\AI测试\AItry.py")
        row_script.addWidget(self.script_edit, 1)
        b_script = QPushButton("选择")
        b_script.clicked.connect(lambda: self._select_file(self.script_edit, "选择训练脚本", "Python (*.py)"))
        row_script.addWidget(b_script)
        c.addLayout(row_script)

        row_python = QHBoxLayout()
        row_python.addWidget(QLabel("Python解释器:"))
        self.python_edit = QLineEdit(sys.executable)
        row_python.addWidget(self.python_edit, 1)
        b_py = QPushButton("选择")
        b_py.clicked.connect(lambda: self._select_file(self.python_edit, "选择Python解释器", "Executable (*.exe);;All Files (*)"))
        row_python.addWidget(b_py)
        c.addLayout(row_python)

        row_device = QHBoxLayout()
        row_device.addWidget(QLabel("设备选择:"))
        self.device_combo = QComboBox()
        self.device_combo.addItem("CPU", "cpu")
        for gpu in self._detected_gpus:
            gpu_name = gpu.get("name", "Unknown GPU")
            gpu_mem = gpu.get("memory_total", "")
            text = f"GPU {gpu.get('index', 0)}: {gpu_name}"
            if gpu_mem:
                text = f"{text} ({gpu_mem})"
            self.device_combo.addItem(text, f"gpu:{gpu.get('index', 0)}")
        self.device_combo.currentIndexChanged.connect(lambda _=0: self._refresh_hardware_usage())
        row_device.addWidget(self.device_combo, 1)
        row_device.addStretch()
        c.addLayout(row_device)

        row_mode = QHBoxLayout()
        row_mode.addWidget(QLabel("训练任务模式:"))
        self.train_mode_combo = QComboBox()
        self.train_mode_combo.addItem("本地数据训练", MODE_LOCAL)
        self.train_mode_combo.addItem("网络下载数据集并训练", MODE_NET_DATASET)
        self.train_mode_combo.addItem("迁移学习（网络数据集）", MODE_TRANSFER)
        self.train_mode_combo.currentIndexChanged.connect(self._on_train_mode_changed)
        row_mode.addWidget(self.train_mode_combo)
        row_mode.addStretch()
        c.addLayout(row_mode)

        self.net_section = QFrame()
        self.net_section.setStyleSheet("QFrame{border:1px solid #eee; border-radius:8px; background:#fcfcfc;} QLabel{font-weight:bold;}")
        net_layout = QVBoxLayout(self.net_section)
        net_layout.setContentsMargins(10, 10, 10, 10)
        net_layout.setSpacing(8)
        net_layout.addWidget(QLabel("网络数据集来源"))

        row_net_source = QHBoxLayout()
        row_net_source.addWidget(QLabel("来源类型:"))
        self.net_source_combo = QComboBox()
        self.net_source_combo.addItem("URL ZIP/压缩包", "url_zip")
        self.net_source_combo.addItem("torchvision: MNIST", "torchvision_mnist")
        self.net_source_combo.addItem("torchvision: FashionMNIST", "torchvision_fashionmnist")
        self.net_source_combo.addItem("torchvision: CIFAR10", "torchvision_cifar10")
        self.net_source_combo.addItem("torchvision: CIFAR100", "torchvision_cifar100")
        self.net_source_combo.currentIndexChanged.connect(self._on_net_source_changed)
        row_net_source.addWidget(self.net_source_combo)
        row_net_source.addStretch()
        net_layout.addLayout(row_net_source)

        row_net_url = QHBoxLayout()
        row_net_url.addWidget(QLabel("数据集URL:"))
        self.net_url_edit = QLineEdit()
        self.net_url_edit.setPlaceholderText("https://example.com/dataset.zip")
        row_net_url.addWidget(self.net_url_edit, 1)
        net_layout.addLayout(row_net_url)

        row_net_dir = QHBoxLayout()
        row_net_dir.addWidget(QLabel("下载目录:"))
        self.net_dir_edit = QLineEdit(AI_DATASET_DIR)
        row_net_dir.addWidget(self.net_dir_edit, 1)
        b_net_dir = QPushButton("浏览")
        b_net_dir.clicked.connect(lambda: self._select_folder(self.net_dir_edit))
        row_net_dir.addWidget(b_net_dir)
        net_layout.addLayout(row_net_dir)
        c.addWidget(self.net_section)

        self.transfer_section = QFrame()
        self.transfer_section.setStyleSheet("QFrame{border:1px solid #eee; border-radius:8px; background:#fcfcfc;} QLabel{font-weight:bold;}")
        trans_layout = QVBoxLayout(self.transfer_section)
        trans_layout.setContentsMargins(10, 10, 10, 10)
        trans_layout.setSpacing(8)
        trans_layout.addWidget(QLabel("迁移学习配置"))

        row_backbone = QHBoxLayout()
        row_backbone.addWidget(QLabel("主干网络:"))
        self.transfer_backbone_combo = QComboBox()
        self.transfer_backbone_combo.addItems(["resnet18", "resnet50", "efficientnet_b0", "mobilenet_v3_large", "vit_b_16"])
        row_backbone.addWidget(self.transfer_backbone_combo)
        row_backbone.addWidget(QLabel("输入尺寸:"))
        self.transfer_input_spin = QSpinBox()
        self.transfer_input_spin.setRange(64, 1024)
        self.transfer_input_spin.setValue(224)
        row_backbone.addWidget(self.transfer_input_spin)
        row_backbone.addStretch()
        trans_layout.addLayout(row_backbone)

        row_transfer_flags = QHBoxLayout()
        self.transfer_pretrained_chk = QCheckBox("使用预训练权重")
        self.transfer_pretrained_chk.setChecked(True)
        row_transfer_flags.addWidget(self.transfer_pretrained_chk)
        self.transfer_freeze_chk = QCheckBox("冻结主干（只训分类头）")
        self.transfer_freeze_chk.setChecked(True)
        row_transfer_flags.addWidget(self.transfer_freeze_chk)
        row_transfer_flags.addWidget(QLabel("微调策略:"))
        self.transfer_strategy_combo = QComboBox()
        self.transfer_strategy_combo.addItems(["head_only", "last_block", "full_finetune"])
        row_transfer_flags.addWidget(self.transfer_strategy_combo)
        row_transfer_flags.addStretch()
        trans_layout.addLayout(row_transfer_flags)
        c.addWidget(self.transfer_section)

        row_data_train = QHBoxLayout()
        row_data_train.addWidget(QLabel("训练集位置:"))
        self.train_data_edit = QLineEdit()
        self.train_data_edit.setPlaceholderText("训练集目录/文件")
        row_data_train.addWidget(self.train_data_edit, 1)
        b_train = QPushButton("浏览")
        b_train.clicked.connect(lambda: self._select_any_path(self.train_data_edit))
        row_data_train.addWidget(b_train)
        c.addLayout(row_data_train)

        row_data_val = QHBoxLayout()
        self.val_split_chk = QCheckBox("从训练集随机划分验证集")
        self.val_split_chk.setChecked(True)
        self.val_split_chk.toggled.connect(self._on_val_split_toggled)
        row_data_val.addWidget(self.val_split_chk)
        row_data_val.addWidget(QLabel("比例:"))
        self.val_split_spin = QDoubleSpinBox()
        self.val_split_spin.setRange(0.01, 0.50)
        self.val_split_spin.setDecimals(2)
        self.val_split_spin.setSingleStep(0.01)
        self.val_split_spin.setValue(0.10)
        row_data_val.addWidget(self.val_split_spin)
        row_data_val.addStretch()
        c.addLayout(row_data_val)

        row_data_val2 = QHBoxLayout()
        row_data_val2.addWidget(QLabel("验证集位置:"))
        self.val_data_edit = QLineEdit()
        self.val_data_edit.setPlaceholderText("关闭“随机划分”后可手动指定")
        row_data_val2.addWidget(self.val_data_edit, 1)
        b_val = QPushButton("浏览")
        b_val.clicked.connect(lambda: self._select_any_path(self.val_data_edit))
        row_data_val2.addWidget(b_val)
        c.addLayout(row_data_val2)

        row_data_test = QHBoxLayout()
        row_data_test.addWidget(QLabel("测试集位置:"))
        self.test_data_edit = QLineEdit()
        self.test_data_edit.setPlaceholderText("测试集目录/文件（可选）")
        row_data_test.addWidget(self.test_data_edit, 1)
        b_test = QPushButton("浏览")
        b_test.clicked.connect(lambda: self._select_any_path(self.test_data_edit))
        row_data_test.addWidget(b_test)
        c.addLayout(row_data_test)

        self.preview_frame = QFrame()
        self.preview_frame.setStyleSheet("QFrame{background:white;border:1px solid #EAEAEA;border-radius:10px;} QLabel{border:none;color:#444;font-weight:bold;}")
        preview_layout = QVBoxLayout(self.preview_frame)
        preview_layout.setContentsMargins(12, 12, 12, 12)
        preview_layout.setSpacing(10)

        preview_title = QLabel("训练集展示（参考 show.py）")
        preview_layout.addWidget(preview_title)

        row_prev_paths = QHBoxLayout()
        row_prev_paths.addWidget(QLabel("CSV路径:"))
        self.preview_csv_edit = QLineEdit()
        self.preview_csv_edit.setPlaceholderText("例如: archive/train.csv")
        row_prev_paths.addWidget(self.preview_csv_edit, 1)
        b_prev_csv = QPushButton("浏览")
        b_prev_csv.clicked.connect(lambda: self._select_file(self.preview_csv_edit, "选择训练CSV", "CSV (*.csv);;All Files (*)"))
        row_prev_paths.addWidget(b_prev_csv)
        preview_layout.addLayout(row_prev_paths)

        row_prev_img = QHBoxLayout()
        row_prev_img.addWidget(QLabel("图片目录:"))
        self.preview_img_dir_edit = QLineEdit()
        self.preview_img_dir_edit.setPlaceholderText("例如: archive/train_images")
        row_prev_img.addWidget(self.preview_img_dir_edit, 1)
        b_prev_dir = QPushButton("浏览")
        b_prev_dir.clicked.connect(lambda: self._select_folder(self.preview_img_dir_edit))
        row_prev_img.addWidget(b_prev_dir)
        preview_layout.addLayout(row_prev_img)

        row_prev_opts = QHBoxLayout()
        row_prev_opts.addWidget(QLabel("行:"))
        self.preview_rows_spin = QSpinBox()
        self.preview_rows_spin.setRange(1, 12)
        self.preview_rows_spin.setValue(3)
        row_prev_opts.addWidget(self.preview_rows_spin)
        row_prev_opts.addWidget(QLabel("列:"))
        self.preview_cols_spin = QSpinBox()
        self.preview_cols_spin.setRange(1, 12)
        self.preview_cols_spin.setValue(3)
        row_prev_opts.addWidget(self.preview_cols_spin)
        self.preview_btn_data = QPushButton("生成训练集预览图")
        self.preview_btn_data.clicked.connect(self._generate_dataset_preview)
        row_prev_opts.addWidget(self.preview_btn_data)
        self.open_preview_dir_btn = QPushButton("打开预览目录")
        self.open_preview_dir_btn.clicked.connect(self._open_preview_dir)
        row_prev_opts.addWidget(self.open_preview_dir_btn)
        row_prev_opts.addStretch()
        preview_layout.addLayout(row_prev_opts)

        row_preset = QHBoxLayout()
        row_preset.addWidget(QLabel("训练预设:"))
        self.preset_combo = QComboBox()
        self.preset_combo.addItem("自定义", "custom")
        self.preset_combo.addItem("快速验证（小批量）", "fast")
        self.preset_combo.addItem("平衡（推荐）", "balanced")
        self.preset_combo.addItem("高精度（更慢）", "accurate")
        self.preset_combo.currentIndexChanged.connect(self._apply_preset)
        row_preset.addWidget(self.preset_combo)
        row_preset.addStretch()
        c.addLayout(row_preset)

        row_optuna = QHBoxLayout()
        self.optuna_enable_chk = QCheckBox("超参数搜索模式（Optuna）")
        self.optuna_enable_chk.toggled.connect(self._on_optuna_toggled)
        row_optuna.addWidget(self.optuna_enable_chk)
        row_optuna.addWidget(QLabel("LR范围:"))
        self.optuna_lr_range_edit = QLineEdit("0.0001-0.01")
        self.optuna_lr_range_edit.setPlaceholderText("例如: 0.0001-0.01")
        self.optuna_lr_range_edit.setMaximumWidth(150)
        row_optuna.addWidget(self.optuna_lr_range_edit)
        row_optuna.addWidget(QLabel("Batch范围:"))
        self.optuna_batch_range_edit = QLineEdit("32-256")
        self.optuna_batch_range_edit.setPlaceholderText("例如: 32-256")
        self.optuna_batch_range_edit.setMaximumWidth(120)
        row_optuna.addWidget(self.optuna_batch_range_edit)
        row_optuna.addWidget(QLabel("试验次数:"))
        self.optuna_trials_spin = QSpinBox()
        self.optuna_trials_spin.setRange(1, 10000)
        self.optuna_trials_spin.setValue(20)
        row_optuna.addWidget(self.optuna_trials_spin)
        self.optuna_start_btn = QPushButton("开始搜索")
        self.optuna_start_btn.clicked.connect(self._start_optuna_search)
        row_optuna.addWidget(self.optuna_start_btn)
        row_optuna.addStretch()
        c.addLayout(row_optuna)
        if optuna is None:
            self.optuna_enable_chk.setChecked(False)
            self.optuna_enable_chk.setEnabled(False)
            self.optuna_enable_chk.setText("超参数搜索模式（未安装 optuna）")
            self.optuna_start_btn.setEnabled(False)
        self._on_optuna_toggled(False)

        row_model = QHBoxLayout()
        row_model.addWidget(QLabel("模型:"))
        self.model_combo = QComboBox()
        self.model_combo.addItems(["MNISTCNN", "DeepMNISTCNN", "VeryDeepMNISTCNN", "ResNet18", "Custom"])
        row_model.addWidget(self.model_combo)
        row_model.addWidget(QLabel("优化器:"))
        self.optimizer_combo = QComboBox()
        self.optimizer_combo.addItems(["Adam", "AdamW", "SGD"])
        row_model.addWidget(self.optimizer_combo)
        row_model.addWidget(QLabel("调度器:"))
        self.scheduler_combo = QComboBox()
        self.scheduler_combo.addItems(["ReduceLROnPlateau", "Cosine", "StepLR", "None"])
        row_model.addWidget(self.scheduler_combo)
        c.addLayout(row_model)

        row_hp = QHBoxLayout()
        row_hp.addWidget(QLabel("Epochs:"))
        self.epochs_spin = QSpinBox()
        self.epochs_spin.setRange(1, 10000)
        self.epochs_spin.setValue(20)
        row_hp.addWidget(self.epochs_spin)
        row_hp.addWidget(QLabel("Batch:"))
        self.batch_spin = QSpinBox()
        self.batch_spin.setRange(1, 8192)
        self.batch_spin.setValue(128)
        row_hp.addWidget(self.batch_spin)
        row_hp.addWidget(QLabel("LR:"))
        self.lr_spin = QDoubleSpinBox()
        self.lr_spin.setDecimals(6)
        self.lr_spin.setRange(0.000001, 10.0)
        self.lr_spin.setValue(0.0008)
        self.lr_spin.setSingleStep(0.0001)
        row_hp.addWidget(self.lr_spin)
        self.grid_btn = QPushButton("生成网格")
        self.grid_btn.clicked.connect(self._generate_grid_tasks)
        row_hp.addWidget(self.grid_btn)
        row_hp.addWidget(QLabel("Workers:"))
        self.workers_spin = QSpinBox()
        self.workers_spin.setRange(0, 32)
        self.workers_spin.setValue(4)
        row_hp.addWidget(self.workers_spin)
        c.addLayout(row_hp)

        row_misc = QHBoxLayout()
        self.amp_chk = QCheckBox("混合精度 AMP")
        self.amp_chk.setChecked(True)
        row_misc.addWidget(self.amp_chk)
        self.early_stop_chk = QCheckBox("启用早停")
        self.early_stop_chk.setChecked(True)
        row_misc.addWidget(self.early_stop_chk)
        row_misc.addWidget(QLabel("早停耐心:"))
        self.early_stop_spin = QSpinBox()
        self.early_stop_spin.setRange(1, 200)
        self.early_stop_spin.setValue(7)
        row_misc.addWidget(self.early_stop_spin)
        row_misc.addWidget(QLabel("Seed:"))
        self.seed_spin = QSpinBox()
        self.seed_spin.setRange(0, 999999)
        self.seed_spin.setValue(4)
        row_misc.addWidget(self.seed_spin)
        row_misc.addStretch()
        c.addLayout(row_misc)

        aug_title = QLabel("数据增强（可选）")
        c.addWidget(aug_title)
        aug_grid = QGridLayout()
        self.aug_checks = {}
        aug_names = [
            ("random_rotation", "随机旋转"),
            ("random_affine", "仿射变换"),
            ("random_crop", "随机裁剪"),
            ("color_jitter", "颜色扰动"),
            ("horizontal_flip", "水平翻转"),
            ("vertical_flip", "垂直翻转"),
            ("random_erasing", "随机擦除"),
            ("mixup", "MixUp"),
            ("cutmix", "CutMix"),
            ("label_smoothing", "标签平滑"),
        ]
        for i, (key, text) in enumerate(aug_names):
            chk = QCheckBox(text)
            self.aug_checks[key] = chk
            aug_grid.addWidget(chk, i // 5, i % 5)
        c.addLayout(aug_grid)

        row_extra = QHBoxLayout()
        self.pass_args_chk = QCheckBox("附加通用参数到命令行")
        self.pass_args_chk.setChecked(False)
        row_extra.addWidget(self.pass_args_chk)
        row_extra.addWidget(QLabel("额外参数:"))
        self.extra_args_edit = QLineEdit()
        self.extra_args_edit.setPlaceholderText("--foo bar")
        row_extra.addWidget(self.extra_args_edit, 1)
        c.addLayout(row_extra)

        action = QHBoxLayout()
        self.preview_btn = QPushButton("预览配置")
        self.preview_btn.clicked.connect(self._preview_config)
        action.addWidget(self.preview_btn)
        self.add_queue_btn = QPushButton("加入队列")
        self.add_queue_btn.clicked.connect(self._add_current_config_to_queue)
        action.addWidget(self.add_queue_btn)
        self.start_queue_btn = QPushButton("开始队列")
        self.start_queue_btn.clicked.connect(self._start_queue)
        action.addWidget(self.start_queue_btn)
        self.clear_queue_btn = QPushButton("清空队列")
        self.clear_queue_btn.clicked.connect(self._clear_queue)
        action.addWidget(self.clear_queue_btn)
        self.stop_btn = QPushButton("停止")
        self.stop_btn.setEnabled(False)
        self.stop_btn.clicked.connect(self._stop_train)
        action.addWidget(self.stop_btn)
        action.addStretch()
        action_widget = QWidget()
        action_widget.setLayout(action)

        queue_frame = QFrame()
        queue_frame.setStyleSheet("QFrame{background:white;border:1px solid #EAEAEA;border-radius:10px;} QLabel{border:none;}")
        queue_layout = QVBoxLayout(queue_frame)
        queue_layout.setContentsMargins(10, 10, 10, 10)
        queue_title = QLabel("任务队列")
        queue_title.setStyleSheet("font-weight:bold; color:#333;")
        queue_layout.addWidget(queue_title)
        self.queue_table = QTableWidget(0, 3)
        self.queue_table.setHorizontalHeaderLabels(["任务", "摘要", "状态"])
        self.queue_table.verticalHeader().setVisible(False)
        self.queue_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.queue_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.queue_table.horizontalHeader().setStretchLastSection(True)
        self.queue_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.queue_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.queue_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.queue_table.setMinimumHeight(150)
        queue_layout.addWidget(self.queue_table)
        upper_row = QHBoxLayout()
        upper_row.addWidget(QLabel("上半区页面:"))
        self.upper_panel_combo = QComboBox()
        self.upper_panel_combo.addItem("训练配置", 0)
        self.upper_panel_combo.addItem("数据预览", 1)
        self.upper_panel_combo.addItem("队列监控", 2)
        self.upper_panel_combo.currentIndexChanged.connect(self._on_upper_panel_changed)
        upper_row.addWidget(self.upper_panel_combo)
        upper_row.addStretch()
        main.addLayout(upper_row)

        self.upper_panel_stack = QStackedWidget()
        page_train = QWidget()
        page_train_layout = QVBoxLayout(page_train)
        page_train_layout.setContentsMargins(0, 0, 0, 0)
        page_train_layout.setSpacing(8)
        page_train_layout.addWidget(cfg)
        self.upper_panel_stack.addWidget(page_train)

        page_preview = QWidget()
        page_preview_layout = QVBoxLayout(page_preview)
        page_preview_layout.setContentsMargins(0, 0, 0, 0)
        page_preview_layout.setSpacing(8)
        page_preview_layout.addWidget(self.preview_frame)
        page_preview_layout.addStretch()
        self.upper_panel_stack.addWidget(page_preview)

        page_queue = QWidget()
        page_queue_layout = QVBoxLayout(page_queue)
        page_queue_layout.setContentsMargins(0, 0, 0, 0)
        page_queue_layout.setSpacing(8)
        page_queue_layout.addWidget(action_widget)
        page_queue_layout.addWidget(queue_frame)
        self.upper_panel_stack.addWidget(page_queue)

        self.upper_panel_scroll = QScrollArea()
        self.upper_panel_scroll.setWidgetResizable(True)
        self.upper_panel_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.upper_panel_scroll.setWidget(self.upper_panel_stack)
        self.upper_panel_scroll.setMinimumHeight(280)
        main.addWidget(self.upper_panel_scroll, 1)

        self.log_text = QTextEdit()
        self.log_text.setReadOnly(True)
        self.log_text.setPlaceholderText("日志输出...")
        monitor_frame = QFrame()
        monitor_frame.setStyleSheet("QFrame{background:white;border:1px solid #EAEAEA;border-radius:10px;} QLabel{border:none;}")
        monitor_layout = QVBoxLayout(monitor_frame)
        monitor_layout.setContentsMargins(10, 10, 10, 10)
        monitor_layout.setSpacing(8)
        mon_head = QHBoxLayout()
        mon_title = QLabel("实时监控")
        mon_title.setStyleSheet("font-weight:bold; color:#333;")
        mon_head.addWidget(mon_title)
        mon_head.addStretch()
        self.tb_logdir_combo = QComboBox()
        self.tb_logdir_combo.setMinimumWidth(240)
        mon_head.addWidget(self.tb_logdir_combo)
        self.tb_start_btn = QPushButton("启动 TensorBoard")
        self.tb_start_btn.clicked.connect(self._start_tensorboard)
        mon_head.addWidget(self.tb_start_btn)
        monitor_layout.addLayout(mon_head)
        self._refresh_tensorboard_log_dirs()
        self._build_monitor_plots(monitor_layout)
        main.addWidget(monitor_frame, 1)

        self.bottom_tabs = QStackedWidget()
        log_tab = QWidget()
        log_layout = QVBoxLayout(log_tab)
        log_layout.setContentsMargins(8, 8, 8, 8)
        log_layout.addWidget(self.log_text)
        self.bottom_tabs.addWidget(log_tab)
        infer_tab = self._build_inference_tab()
        self.bottom_tabs.addWidget(infer_tab)
        export_tab = self._build_export_tab()
        self.bottom_tabs.addWidget(export_tab)
        comparison_tab = self._build_comparison_tab()
        self.bottom_tabs.addWidget(comparison_tab)
        arsenal_tab = self._build_arsenal_tab()
        self.bottom_tabs.addWidget(arsenal_tab)

        feature_row = QHBoxLayout()
        feature_row.addWidget(QLabel("功能面板:"))
        self.feature_panel_combo = QComboBox()
        self.feature_panel_combo.addItem("训练日志", 0)
        self.feature_panel_combo.addItem("模型推理", 1)
        self.feature_panel_combo.addItem("模型导出", 2)
        self.feature_panel_combo.addItem("实验对比", 3)
        self.feature_panel_combo.addItem("资产库", 4)
        self.feature_panel_combo.currentIndexChanged.connect(self._on_feature_panel_changed)
        feature_row.addWidget(self.feature_panel_combo)
        feature_row.addStretch()
        main.addLayout(feature_row)

        # 使用下拉栏控制页面切换，并放入独立滚动区避免内容截断
        self.bottom_tabs.currentChanged.connect(self._sync_feature_panel_combo)
        self.lower_panel_scroll = QScrollArea()
        self.lower_panel_scroll.setWidgetResizable(True)
        self.lower_panel_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.lower_panel_scroll.setWidget(self.bottom_tabs)
        self.lower_panel_scroll.setMinimumHeight(260)
        main.addWidget(self.lower_panel_scroll, 1)

        self.status_label = QLabel("就绪")
        self.status_label.setStyleSheet("color:#777; margin-left:4px;")
        main.addWidget(self.status_label)

        hw_row = QHBoxLayout()
        hw_row.setSpacing(8)
        self.cpu_bar = QProgressBar()
        self.cpu_bar.setRange(0, 100)
        self.cpu_bar.setTextVisible(True)
        self.mem_bar = QProgressBar()
        self.mem_bar.setRange(0, 100)
        self.mem_bar.setTextVisible(True)
        self.gpu_bar = QProgressBar()
        self.gpu_bar.setRange(0, 100)
        self.gpu_bar.setTextVisible(True)
        hw_row.addWidget(self.cpu_bar, 1)
        hw_row.addWidget(self.mem_bar, 1)
        hw_row.addWidget(self.gpu_bar, 1)
        main.addLayout(hw_row)

        self._on_val_split_toggled(self.val_split_chk.isChecked())
        self._on_net_source_changed(0)
        self._on_train_mode_changed(0)
        self._auto_find_latest_weight(silent=True)
        self._on_upper_panel_changed(0)
        self._sync_feature_panel_combo(self.bottom_tabs.currentIndex())

    def _build_inference_tab(self):
        tab = QWidget()
        root = QVBoxLayout(tab)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(8)

        row_weight = QHBoxLayout()
        row_weight.addWidget(QLabel("权重文件:"))
        self.infer_weight_edit = QLineEdit()
        self.infer_weight_edit.setPlaceholderText("自动查找 AI_TRAINER_DIR 下最新 .pth/.pt，或手动指定")
        row_weight.addWidget(self.infer_weight_edit, 1)
        btn_auto_weight = QPushButton("自动查找")
        btn_auto_weight.clicked.connect(lambda: self._auto_find_latest_weight(silent=False))
        row_weight.addWidget(btn_auto_weight)
        btn_pick_weight = QPushButton("选择")
        btn_pick_weight.clicked.connect(
            lambda: self._select_file(self.infer_weight_edit, "选择权重文件", "Weights (*.pt *.pth);;All Files (*)")
        )
        row_weight.addWidget(btn_pick_weight)
        root.addLayout(row_weight)

        row_model = QHBoxLayout()
        row_model.addWidget(QLabel("模型定义:"))
        self.infer_model_def_edit = QLineEdit()
        self.infer_model_def_edit.setPlaceholderText("模型定义 Python 文件（包含可实例化模型类）")
        row_model.addWidget(self.infer_model_def_edit, 1)
        btn_pick_model_def = QPushButton("选择")
        btn_pick_model_def.clicked.connect(
            lambda: self._select_file(self.infer_model_def_edit, "选择模型定义文件", "Python (*.py)")
        )
        row_model.addWidget(btn_pick_model_def)
        root.addLayout(row_model)

        row_meta = QHBoxLayout()
        row_meta.addWidget(QLabel("模型类名:"))
        self.infer_model_class_edit = QLineEdit("Model")
        row_meta.addWidget(self.infer_model_class_edit)
        row_meta.addWidget(QLabel("类别数:"))
        self.infer_num_classes_spin = QSpinBox()
        self.infer_num_classes_spin.setRange(2, 100000)
        self.infer_num_classes_spin.setValue(1000)
        row_meta.addWidget(self.infer_num_classes_spin)
        row_meta.addWidget(QLabel("输入尺寸:"))
        self.infer_input_size_spin = QSpinBox()
        self.infer_input_size_spin.setRange(32, 4096)
        self.infer_input_size_spin.setValue(224)
        row_meta.addWidget(self.infer_input_size_spin)
        row_meta.addStretch()
        root.addLayout(row_meta)

        row_label = QHBoxLayout()
        row_label.addWidget(QLabel("标签文件:"))
        self.infer_labels_edit = QLineEdit()
        self.infer_labels_edit.setPlaceholderText("每行一个类别名（可选）")
        row_label.addWidget(self.infer_labels_edit, 1)
        btn_pick_labels = QPushButton("选择")
        btn_pick_labels.clicked.connect(
            lambda: self._select_file(self.infer_labels_edit, "选择标签文件", "Text (*.txt);;All Files (*)")
        )
        row_label.addWidget(btn_pick_labels)
        root.addLayout(row_label)

        self.infer_drop_label = ImageDropLabel()
        self.infer_drop_label.file_dropped.connect(self._set_infer_image)
        root.addWidget(self.infer_drop_label)

        row_image = QHBoxLayout()
        self.infer_image_edit = QLineEdit()
        self.infer_image_edit.setPlaceholderText("图片路径")
        row_image.addWidget(self.infer_image_edit, 1)
        btn_pick_image = QPushButton("选择图片")
        btn_pick_image.clicked.connect(self._pick_infer_image)
        row_image.addWidget(btn_pick_image)
        self.infer_run_btn = QPushButton("开始推理")
        self.infer_run_btn.clicked.connect(self._start_inference)
        row_image.addWidget(self.infer_run_btn)
        root.addLayout(row_image)

        result_frame = QFrame()
        result_frame.setStyleSheet("QFrame{background:#FCFCFC;border:1px solid #EAEAEA;border-radius:8px;}")
        result_layout = QVBoxLayout(result_frame)
        self.infer_result_label = QLabel("预测类别: -")
        self.infer_conf_label = QLabel("置信度: -")
        result_layout.addWidget(self.infer_result_label)
        result_layout.addWidget(self.infer_conf_label)
        self.infer_top3_table = QTableWidget(0, 3)
        self.infer_top3_table.setHorizontalHeaderLabels(["类别", "概率", "置信条"])
        self.infer_top3_table.verticalHeader().setVisible(False)
        self.infer_top3_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.infer_top3_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.infer_top3_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.infer_top3_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.infer_top3_table.setMinimumHeight(130)
        result_layout.addWidget(self.infer_top3_table)
        root.addWidget(result_frame)
        return tab

    def _build_export_tab(self):
        tab = QWidget()
        root = QVBoxLayout(tab)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(8)

        row_weight = QHBoxLayout()
        row_weight.addWidget(QLabel("权重文件(.pth/.pt):"))
        self.export_weight_edit = QLineEdit()
        row_weight.addWidget(self.export_weight_edit, 1)
        btn_weight = QPushButton("选择")
        btn_weight.clicked.connect(
            lambda: self._select_file(self.export_weight_edit, "选择权重文件", "Weights (*.pt *.pth);;All Files (*)")
        )
        row_weight.addWidget(btn_weight)
        root.addLayout(row_weight)

        row_model = QHBoxLayout()
        row_model.addWidget(QLabel("模型定义(.py):"))
        self.export_model_def_edit = QLineEdit()
        row_model.addWidget(self.export_model_def_edit, 1)
        btn_model = QPushButton("选择")
        btn_model.clicked.connect(
            lambda: self._select_file(self.export_model_def_edit, "选择模型定义文件", "Python (*.py)")
        )
        row_model.addWidget(btn_model)
        row_model.addWidget(QLabel("类名:"))
        self.export_model_class_edit = QLineEdit("Model")
        self.export_model_class_edit.setMaximumWidth(180)
        row_model.addWidget(self.export_model_class_edit)
        root.addLayout(row_model)

        row_cfg = QHBoxLayout()
        row_cfg.addWidget(QLabel("Input Shape:"))
        self.export_input_shape_edit = QLineEdit("1,3,224,224")
        self.export_input_shape_edit.setMaximumWidth(220)
        row_cfg.addWidget(self.export_input_shape_edit)
        row_cfg.addWidget(QLabel("Opset:"))
        self.export_opset_spin = QSpinBox()
        self.export_opset_spin.setRange(9, 20)
        self.export_opset_spin.setValue(13)
        row_cfg.addWidget(self.export_opset_spin)
        row_cfg.addStretch()
        root.addLayout(row_cfg)

        row_out = QHBoxLayout()
        row_out.addWidget(QLabel("输出文件:"))
        self.export_output_edit = QLineEdit()
        self.export_output_edit.setPlaceholderText("留空自动输出到 ai_trainer/exports")
        row_out.addWidget(self.export_output_edit, 1)
        btn_out = QPushButton("选择")
        btn_out.clicked.connect(
            lambda: self._select_save_file(self.export_output_edit, "选择导出文件", "ONNX (*.onnx)")
        )
        row_out.addWidget(btn_out)
        self.export_copy_infer_btn = QPushButton("复用推理配置")
        self.export_copy_infer_btn.clicked.connect(self._copy_export_from_infer)
        row_out.addWidget(self.export_copy_infer_btn)
        root.addLayout(row_out)

        row_act = QHBoxLayout()
        self.export_btn = QPushButton("转换为 ONNX")
        self.export_btn.clicked.connect(self._start_export_model)
        row_act.addWidget(self.export_btn)
        row_act.addStretch()
        root.addLayout(row_act)

        self.export_result_label = QLabel("导出结果: -")
        root.addWidget(self.export_result_label)
        self.export_log_text = QTextEdit()
        self.export_log_text.setReadOnly(True)
        self.export_log_text.setPlaceholderText("导出日志...")
        root.addWidget(self.export_log_text, 1)
        return tab

    def _build_comparison_tab(self):
        tab = QWidget()
        root = QVBoxLayout(tab)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(8)

        top = QHBoxLayout()
        self.comparison_refresh_btn = QPushButton("刷新数据")
        self.comparison_refresh_btn.clicked.connect(self._refresh_comparison_data)
        top.addWidget(self.comparison_refresh_btn)
        top.addStretch()
        root.addLayout(top)

        self.comparison_table = QTableWidget(0, 7)
        self.comparison_table.setHorizontalHeaderLabels(
            ["运行ID (目录名)", "最佳验证准确率", "最终训练Loss", "学习率", "Batch Size", "总耗时", "状态"]
        )
        self.comparison_table.verticalHeader().setVisible(False)
        self.comparison_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.comparison_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.comparison_table.setSortingEnabled(True)
        self.comparison_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.comparison_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.comparison_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.comparison_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self.comparison_table.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        self.comparison_table.horizontalHeader().setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
        self.comparison_table.horizontalHeader().setSectionResizeMode(6, QHeaderView.ResizeMode.ResizeToContents)
        self.comparison_table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.comparison_table.customContextMenuRequested.connect(self._on_comparison_context_menu)
        root.addWidget(self.comparison_table, 1)
        return tab

    def _build_arsenal_tab(self):
        tab = QWidget()
        root = QVBoxLayout(tab)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(8)
        self.arsenal_tabs = QTabWidget()
        self.arsenal_tabs.addTab(self._build_config_presets_tab(), "配置预设")
        self.arsenal_tabs.addTab(self._build_model_zoo_tab(), "模型动物园")
        root.addWidget(self.arsenal_tabs, 1)
        self._refresh_config_presets_list()
        self._refresh_model_zoo_table()
        return tab

    def _build_config_presets_tab(self):
        tab = QWidget()
        root = QVBoxLayout(tab)
        root.setContentsMargins(8, 8, 8, 8)
        root.setSpacing(8)
        self.config_presets_list = QListWidget()
        root.addWidget(self.config_presets_list, 1)
        btns = QHBoxLayout()
        self.load_preset_btn = QPushButton("加载选中预设")
        self.load_preset_btn.clicked.connect(self._load_selected_preset)
        btns.addWidget(self.load_preset_btn)
        self.save_preset_btn = QPushButton("将当前配置存为预设")
        self.save_preset_btn.clicked.connect(self._save_current_as_preset)
        btns.addWidget(self.save_preset_btn)
        self.delete_preset_btn = QPushButton("删除选中预set")
        self.delete_preset_btn.clicked.connect(self._delete_selected_preset)
        btns.addWidget(self.delete_preset_btn)
        btns.addStretch()
        root.addLayout(btns)
        return tab

    def _build_model_zoo_tab(self):
        tab = QWidget()
        root = QVBoxLayout(tab)
        root.setContentsMargins(8, 8, 8, 8)
        root.setSpacing(8)
        self.model_zoo_table = QTableWidget(0, 5)
        self.model_zoo_table.setHorizontalHeaderLabels(["模型名称", "最佳Acc", "模型格式", "文件大小", "创建日期"])
        self.model_zoo_table.verticalHeader().setVisible(False)
        self.model_zoo_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.model_zoo_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.model_zoo_table.setSortingEnabled(True)
        self.model_zoo_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.model_zoo_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.model_zoo_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.model_zoo_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self.model_zoo_table.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        self.model_zoo_table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.model_zoo_table.customContextMenuRequested.connect(self._on_model_zoo_context_menu)
        root.addWidget(self.model_zoo_table, 1)
        return tab

    def _refresh_config_presets_list(self):
        if not hasattr(self, "config_presets_list"):
            return
        os.makedirs(AI_CONFIG_PRESETS_DIR, exist_ok=True)
        self.config_presets_list.clear()
        names = [n for n in os.listdir(AI_CONFIG_PRESETS_DIR) if n.lower().endswith(".json")]
        names.sort()
        for n in names:
            self.config_presets_list.addItem(os.path.splitext(n)[0])

    def _save_current_as_preset(self):
        name, ok = QInputDialog.getText(self, "保存预设", "请输入预设名称:")
        if not ok:
            return
        name = str(name or "").strip()
        if not name:
            QMessageBox.warning(self, "提示", "预设名称不能为空。")
            return
        safe_name = re.sub(r"[\\/:*?\"<>|]", "_", name)
        cfg = self._collect_config()
        os.makedirs(AI_CONFIG_PRESETS_DIR, exist_ok=True)
        path = os.path.join(AI_CONFIG_PRESETS_DIR, f"{safe_name}.json")
        try:
            with open(path, "w", encoding="utf-8") as f:
                json.dump(cfg, f, ensure_ascii=False, indent=2)
            self._refresh_config_presets_list()
            self._set_status(f"已保存预设: {safe_name}")
        except Exception as e:
            QMessageBox.warning(self, "保存失败", f"预设保存失败: {e}")

    def _load_selected_preset(self):
        if not hasattr(self, "config_presets_list"):
            return
        item = self.config_presets_list.currentItem()
        if item is None:
            QMessageBox.information(self, "提示", "请先选择一个预设。")
            return
        name = item.text().strip()
        path = os.path.join(AI_CONFIG_PRESETS_DIR, f"{name}.json")
        if not os.path.isfile(path):
            QMessageBox.warning(self, "提示", "预设文件不存在。")
            self._refresh_config_presets_list()
            return
        try:
            with open(path, "r", encoding="utf-8") as f:
                cfg = json.load(f)
            if not isinstance(cfg, dict):
                raise RuntimeError("预设内容无效。")
            self._apply_config_dict(cfg)
            self._set_status(f"已加载预设: {name}")
        except Exception as e:
            QMessageBox.warning(self, "加载失败", f"预设加载失败: {e}")

    def _delete_selected_preset(self):
        if not hasattr(self, "config_presets_list"):
            return
        item = self.config_presets_list.currentItem()
        if item is None:
            QMessageBox.information(self, "提示", "请先选择一个预设。")
            return
        name = item.text().strip()
        path = os.path.join(AI_CONFIG_PRESETS_DIR, f"{name}.json")
        if not os.path.isfile(path):
            self._refresh_config_presets_list()
            return
        try:
            os.remove(path)
            self._refresh_config_presets_list()
            self._set_status(f"已删除预设: {name}")
        except Exception as e:
            QMessageBox.warning(self, "删除失败", f"预设删除失败: {e}")

    def _refresh_model_zoo_table(self):
        if not hasattr(self, "model_zoo_table"):
            return
        records = []
        for row in self._comparison_rows:
            run_id = str(row.get("run_id", ""))
            best_acc = row.get("best_val_acc")
            for mf in row.get("model_files", []) or []:
                path = str(mf.get("path", ""))
                if not path:
                    continue
                size_bytes = int(mf.get("size_bytes", 0) or 0)
                ctime = float(mf.get("ctime", 0) or 0)
                ext = str(mf.get("ext", "")).lower()
                records.append(
                    {
                        "run_id": run_id,
                        "best_acc": best_acc,
                        "ext": ext,
                        "path": path,
                        "size_bytes": size_bytes,
                        "ctime": ctime,
                    }
                )

        self.model_zoo_table.setUpdatesEnabled(False)
        self.model_zoo_table.setSortingEnabled(False)
        self.model_zoo_table.setRowCount(len(records))
        for r, rec in enumerate(records):
            name_item = QTableWidgetItem(rec["run_id"])
            name_item.setData(Qt.ItemDataRole.UserRole, rec["path"])
            acc = rec["best_acc"]
            acc_item = QTableWidgetItem("-" if acc is None else f"{float(acc):.4f}")
            acc_item.setData(Qt.ItemDataRole.EditRole, -1.0 if acc is None else float(acc))
            ext_item = QTableWidgetItem(rec["ext"] or "-")
            size_mb = rec["size_bytes"] / (1024 * 1024) if rec["size_bytes"] > 0 else 0.0
            size_item = QTableWidgetItem(f"{size_mb:.2f} MB")
            size_item.setData(Qt.ItemDataRole.EditRole, int(rec["size_bytes"]))
            ctime = rec["ctime"]
            if ctime > 0:
                dt = datetime.datetime.fromtimestamp(ctime).strftime("%Y-%m-%d %H:%M:%S")
            else:
                dt = "-"
            ctime_item = QTableWidgetItem(dt)
            ctime_item.setData(Qt.ItemDataRole.EditRole, float(ctime))
            self.model_zoo_table.setItem(r, 0, name_item)
            self.model_zoo_table.setItem(r, 1, acc_item)
            self.model_zoo_table.setItem(r, 2, ext_item)
            self.model_zoo_table.setItem(r, 3, size_item)
            self.model_zoo_table.setItem(r, 4, ctime_item)
        self.model_zoo_table.setSortingEnabled(True)
        self.model_zoo_table.setUpdatesEnabled(True)

    def _on_model_zoo_context_menu(self, pos):
        if not hasattr(self, "model_zoo_table"):
            return
        idx = self.model_zoo_table.indexAt(pos)
        if not idx.isValid():
            return
        self.model_zoo_table.selectRow(idx.row())
        item = self.model_zoo_table.item(idx.row(), 0)
        if item is None:
            return
        path = str(item.data(Qt.ItemDataRole.UserRole) or "")
        if not path:
            return
        menu = QMenu(self)
        act_infer = menu.addAction("一键加载到推理面板")
        act_export = menu.addAction("一键加载到导出面板")
        act_show = menu.addAction("在文件浏览器中显示")
        chosen = menu.exec(self.model_zoo_table.viewport().mapToGlobal(pos))
        if chosen == act_infer:
            if hasattr(self, "infer_weight_edit"):
                self.infer_weight_edit.setText(path)
                if hasattr(self, "bottom_tabs"):
                    self.bottom_tabs.setCurrentIndex(1)
        elif chosen == act_export:
            if hasattr(self, "export_weight_edit"):
                self.export_weight_edit.setText(path)
                if hasattr(self, "bottom_tabs"):
                    self.bottom_tabs.setCurrentIndex(2)
        elif chosen == act_show:
            show_path = path if os.path.isdir(path) else os.path.dirname(path)
            if not ShellGateway.open_folder(show_path):
                QMessageBox.warning(self, "打开失败", f"无法打开文件夹：\n{show_path}")

    def _on_feature_panel_changed(self, _idx):
        if not hasattr(self, "feature_panel_combo") or not hasattr(self, "bottom_tabs"):
            return
        tab_idx = int(self.feature_panel_combo.currentData())
        if 0 <= tab_idx < self.bottom_tabs.count() and self.bottom_tabs.currentIndex() != tab_idx:
            self.bottom_tabs.setCurrentIndex(tab_idx)

    def _sync_feature_panel_combo(self, tab_idx):
        if not hasattr(self, "feature_panel_combo"):
            return
        for i in range(self.feature_panel_combo.count()):
            if int(self.feature_panel_combo.itemData(i)) == int(tab_idx):
                if self.feature_panel_combo.currentIndex() != i:
                    self.feature_panel_combo.blockSignals(True)
                    self.feature_panel_combo.setCurrentIndex(i)
                    self.feature_panel_combo.blockSignals(False)
                break

    def _on_upper_panel_changed(self, _idx):
        if not hasattr(self, "upper_panel_combo") or not hasattr(self, "upper_panel_stack"):
            return
        target_idx = int(self.upper_panel_combo.currentData())
        if 0 <= target_idx < self.upper_panel_stack.count():
            self.upper_panel_stack.setCurrentIndex(target_idx)

    def _refresh_comparison_data(self):
        if self._comparison_scan_in_progress:
            QMessageBox.information(self, "提示", "实验数据正在刷新中，请稍候。")
            return
        if self._comparison_scan_worker is None:
            QMessageBox.warning(self, "提示", "实验扫描器不可用，请重启页面后重试。")
            return
        self._comparison_scan_in_progress = True
        self.comparison_refresh_btn.setEnabled(False)
        self.comparison_table.setRowCount(0)
        self.trigger_compare_scan.emit()

    def _on_comparison_scan_finished(self, rows):
        self._comparison_scan_in_progress = False
        self.comparison_refresh_btn.setEnabled(True)
        self._comparison_rows = list(rows or [])
        self.comparison_table.setUpdatesEnabled(False)
        self.comparison_table.setSortingEnabled(False)
        self.comparison_table.setRowCount(len(rows))
        for r, row in enumerate(rows):
            run_dir = str(row.get("run_dir", ""))
            run_id_item = QTableWidgetItem(str(row.get("run_id", "")))
            run_id_item.setData(Qt.ItemDataRole.UserRole, run_dir)

            best = row.get("best_val_acc")
            loss = row.get("final_train_loss")
            lr = row.get("learning_rate")
            bs = row.get("batch_size")
            hrs = row.get("total_hours")
            status = str(row.get("status", "未知"))

            best_item = QTableWidgetItem("-" if best is None else f"{float(best):.4f}")
            best_item.setData(Qt.ItemDataRole.EditRole, -1.0 if best is None else float(best))
            loss_item = QTableWidgetItem("-" if loss is None else f"{float(loss):.6f}")
            loss_item.setData(Qt.ItemDataRole.EditRole, 1e18 if loss is None else float(loss))
            lr_item = QTableWidgetItem("-" if lr is None else f"{float(lr):.8g}")
            lr_item.setData(Qt.ItemDataRole.EditRole, -1.0 if lr is None else float(lr))
            bs_item = QTableWidgetItem("-" if bs is None else str(int(bs)))
            bs_item.setData(Qt.ItemDataRole.EditRole, -1 if bs is None else int(bs))
            hrs_item = QTableWidgetItem("-" if hrs is None else f"{float(hrs):.2f}h")
            hrs_item.setData(Qt.ItemDataRole.EditRole, -1.0 if hrs is None else float(hrs))
            status_item = QTableWidgetItem(status)

            self.comparison_table.setItem(r, 0, run_id_item)
            self.comparison_table.setItem(r, 1, best_item)
            self.comparison_table.setItem(r, 2, loss_item)
            self.comparison_table.setItem(r, 3, lr_item)
            self.comparison_table.setItem(r, 4, bs_item)
            self.comparison_table.setItem(r, 5, hrs_item)
            self.comparison_table.setItem(r, 6, status_item)
        self.comparison_table.setSortingEnabled(True)
        self.comparison_table.setUpdatesEnabled(True)
        self._refresh_model_zoo_table()
        self._set_status(f"实验对比刷新完成，共 {len(rows)} 条记录。")

    def _on_comparison_scan_thread_finished(self):
        self._comparison_scan_thread = None
        self._comparison_scan_worker = None

    def _stop_comparison_scan(self, teardown=False):
        if self._comparison_scan_worker is not None:
            try:
                self.trigger_compare_stop.emit()
            except Exception:
                pass
        if teardown and self._comparison_scan_thread is not None:
            try:
                self._comparison_scan_thread.requestInterruption()
                self._comparison_scan_thread.quit()
            except Exception:
                pass
        self._comparison_scan_in_progress = False

    def _selected_comparison_run_dir(self):
        row = self.comparison_table.currentRow() if hasattr(self, "comparison_table") else -1
        if row < 0:
            return ""
        item = self.comparison_table.item(row, 0)
        if item is None:
            return ""
        return str(item.data(Qt.ItemDataRole.UserRole) or "")

    def _on_comparison_context_menu(self, pos):
        if not hasattr(self, "comparison_table"):
            return
        index = self.comparison_table.indexAt(pos)
        if not index.isValid():
            return
        self.comparison_table.selectRow(index.row())
        run_dir = self._selected_comparison_run_dir()
        if not run_dir:
            return
        menu = QMenu(self)
        act_open = menu.addAction("打开日志目录")
        act_tb = menu.addAction("在 TensorBoard 中单独查看")
        chosen = menu.exec(self.comparison_table.viewport().mapToGlobal(pos))
        if chosen == act_open:
            if not ShellGateway.open_folder(run_dir):
                QMessageBox.warning(self, "打开失败", f"无法打开日志目录：\n{run_dir}")
        elif chosen == act_tb:
            self._start_tensorboard(run_dir)

    def _select_save_file(self, line_edit, title, file_filter):
        path, _ = QFileDialog.getSaveFileName(self, title, line_edit.text().strip() or "", file_filter)
        if path:
            line_edit.setText(path)

    def _copy_export_from_infer(self):
        if hasattr(self, "infer_weight_edit"):
            self.export_weight_edit.setText(self.infer_weight_edit.text().strip())
        if hasattr(self, "infer_model_def_edit"):
            self.export_model_def_edit.setText(self.infer_model_def_edit.text().strip())
        if hasattr(self, "infer_model_class_edit"):
            self.export_model_class_edit.setText(self.infer_model_class_edit.text().strip() or "Model")
        if hasattr(self, "infer_input_size_spin"):
            size = int(self.infer_input_size_spin.value())
            self.export_input_shape_edit.setText(f"1,3,{size},{size}")

    def _collect_export_config(self):
        return {
            "weight_path": self.export_weight_edit.text().strip(),
            "model_def_path": self.export_model_def_edit.text().strip(),
            "model_class_name": self.export_model_class_edit.text().strip() or "Model",
            "input_shape": self.export_input_shape_edit.text().strip(),
            "opset_version": self.export_opset_spin.value(),
            "output_path": self.export_output_edit.text().strip(),
            "num_classes": self.infer_num_classes_spin.value() if hasattr(self, "infer_num_classes_spin") else 1000,
        }

    def _append_export_log(self, line):
        if hasattr(self, "export_log_text"):
            self.export_log_text.append(str(line))

    def _start_export_model(self):
        cfg = self._collect_export_config()
        if not cfg["weight_path"] or not os.path.isfile(cfg["weight_path"]):
            QMessageBox.warning(self, "导出错误", "请先选择有效权重文件。")
            return
        if not cfg["model_def_path"] or not os.path.isfile(cfg["model_def_path"]):
            QMessageBox.warning(self, "导出错误", "请先选择模型定义文件。")
            return
        self.export_btn.setEnabled(False)
        self.export_log_text.clear()
        self.export_result_label.setText("导出结果: 正在导出...")
        self._set_status("模型导出中...")
        self.trigger_export.emit(cfg)

    def _on_export_finished(self, payload):
        self.export_btn.setEnabled(True)
        if not isinstance(payload, dict):
            self.export_result_label.setText("导出结果: 失败")
            self._set_status("模型导出结束。")
            return
        ok = bool(payload.get("ok"))
        msg = str(payload.get("message", "模型导出结束。"))
        self._set_status(msg)
        if not ok:
            self.export_result_label.setText(f"导出结果: 失败 - {msg}")
            QMessageBox.warning(self, "模型导出", msg)
            return
        out_path = str(payload.get("output_path", ""))
        size_bytes = int(payload.get("size_bytes", 0))
        size_mb = size_bytes / (1024 * 1024) if size_bytes > 0 else 0.0
        self.export_result_label.setText(f"导出结果: 成功  {out_path}  ({size_mb:.2f} MB)")
        self._append_export_log(f"[export] success: {out_path}")

    def _select_file(self, line_edit, title, file_filter):
        path, _ = QFileDialog.getOpenFileName(self, title, line_edit.text().strip() or "", file_filter)
        if path:
            line_edit.setText(path)

    def _select_folder(self, line_edit):
        folder = QFileDialog.getExistingDirectory(self, "选择目录", line_edit.text().strip() or "")
        if folder:
            line_edit.setText(folder)

    def _select_any_path(self, line_edit):
        current = line_edit.text().strip()
        folder = QFileDialog.getExistingDirectory(self, "选择目录", current or "")
        if folder:
            line_edit.setText(folder)
            return
        file_path, _ = QFileDialog.getOpenFileName(self, "选择文件", current or "", "All Files (*)")
        if file_path:
            line_edit.setText(file_path)

    def _on_val_split_toggled(self, checked):
        self.val_data_edit.setEnabled(not checked)

    def _on_train_mode_changed(self, _idx):
        mode = self.train_mode_combo.currentData() if hasattr(self, "train_mode_combo") else MODE_LOCAL
        show_net = mode in (MODE_NET_DATASET, MODE_TRANSFER)
        show_transfer = mode == MODE_TRANSFER
        self.net_section.setVisible(show_net)
        self.transfer_section.setVisible(show_transfer)

    def _on_net_source_changed(self, _idx):
        source = self.net_source_combo.currentData() if hasattr(self, "net_source_combo") else "url_zip"
        is_url = source == "url_zip"
        self.net_url_edit.setEnabled(is_url)

    def _infer_preview_paths(self):
        csv_path = self.preview_csv_edit.text().strip()
        img_dir = self.preview_img_dir_edit.text().strip()
        if csv_path and img_dir:
            return csv_path, img_dir

        train_data = self.train_data_edit.text().strip()
        if train_data and os.path.isdir(train_data):
            c1 = os.path.join(train_data, "train.csv")
            d1 = os.path.join(train_data, "train_images")
            if not csv_path and os.path.isfile(c1):
                csv_path = c1
            if not img_dir and os.path.isdir(d1):
                img_dir = d1
        return csv_path, img_dir

    def _generate_dataset_preview(self):
        csv_path, img_dir = self._infer_preview_paths()
        if not csv_path or not os.path.isfile(csv_path):
            QMessageBox.warning(self, "预览失败", "请提供有效的训练CSV路径。")
            return
        if not img_dir or not os.path.isdir(img_dir):
            QMessageBox.warning(self, "预览失败", "请提供有效的训练图片目录。")
            return

        try:
            import pandas as pd
            import matplotlib.pyplot as plt
            import matplotlib.image as mpimg
        except Exception as e:
            QMessageBox.warning(self, "预览失败", f"缺少依赖：{e}\n请安装 pandas/matplotlib。")
            return

        try:
            df = pd.read_csv(csv_path)
        except Exception as e:
            QMessageBox.warning(self, "预览失败", f"CSV读取失败：{e}")
            return
        if len(df) == 0:
            QMessageBox.information(self, "预览提示", "CSV为空，没有可预览样本。")
            return

        image_col = ""
        for col in ["image", "img", "filename", "file_name", "path"]:
            if col in df.columns:
                image_col = col
                break
        if not image_col:
            QMessageBox.warning(self, "预览失败", "CSV中未找到图片列（image/filename/path）。")
            return

        rows = max(1, self.preview_rows_spin.value())
        cols = max(1, self.preview_cols_spin.value())
        total = rows * cols
        sample_df = df.sample(total, random_state=self.seed_spin.value()).reset_index(drop=True) if len(df) > total else df.reset_index(drop=True)

        fig, axes = plt.subplots(rows, cols, figsize=(max(6, cols * 3), max(6, rows * 3)))
        axes = axes.flatten() if total > 1 else [axes]
        meta_cols = [c for c in ["species", "label", "class", "individual_id", "target"] if c in df.columns]

        for i, ax in enumerate(axes):
            ax.axis("off")
            if i >= len(sample_df):
                continue
            row = sample_df.iloc[i]
            img_name = str(row.get(image_col, "")).strip()
            img_path = img_name if os.path.isabs(img_name) else os.path.join(img_dir, img_name)
            if not os.path.isfile(img_path):
                ax.text(0.5, 0.5, "Image Not Found", ha="center", va="center")
                ax.set_title(img_name[:48], fontsize=9)
                continue
            try:
                img = mpimg.imread(img_path)
                ax.imshow(img)
            except Exception:
                ax.text(0.5, 0.5, "Image Read Error", ha="center", va="center")
            title_parts = [os.path.basename(img_name)]
            for mc in meta_cols:
                title_parts.append(f"{mc}:{row.get(mc)}")
            ax.set_title("\n".join(title_parts[:3]), fontsize=9, color="blue")

        plt.tight_layout()
        os.makedirs(AI_PREVIEW_DIR, exist_ok=True)
        out_name = f"dataset_preview_{datetime.datetime.now().strftime('%Y%m%d_%H%M%S')}.png"
        out_path = os.path.join(AI_PREVIEW_DIR, out_name)
        try:
            plt.savefig(out_path, dpi=150, bbox_inches="tight")
        finally:
            plt.close(fig)

        self._append_log(f"[preview] 训练集预览已生成: {out_path}")
        self._set_status("训练集预览图已生成。")
        self._save_last_config(self._collect_config())

    def _open_preview_dir(self):
        os.makedirs(AI_PREVIEW_DIR, exist_ok=True)
        if not ShellGateway.open_folder(AI_PREVIEW_DIR):
            QMessageBox.warning(self, "打开失败", f"无法打开预览目录：\n{AI_PREVIEW_DIR}")

    def _apply_preset(self):
        preset = self.preset_combo.currentData()
        if preset == "fast":
            self.epochs_spin.setValue(5)
            self.batch_spin.setValue(64)
            self.lr_spin.setValue(0.0010)
            self.amp_chk.setChecked(True)
            self.early_stop_chk.setChecked(True)
            self.early_stop_spin.setValue(3)
            for k, chk in self.aug_checks.items():
                chk.setChecked(k in {"random_rotation", "random_affine"})
        elif preset == "balanced":
            self.epochs_spin.setValue(20)
            self.batch_spin.setValue(128)
            self.lr_spin.setValue(0.0008)
            self.amp_chk.setChecked(True)
            self.early_stop_chk.setChecked(True)
            self.early_stop_spin.setValue(7)
            for k, chk in self.aug_checks.items():
                chk.setChecked(k in {"random_rotation", "random_affine", "random_erasing"})
        elif preset == "accurate":
            self.epochs_spin.setValue(60)
            self.batch_spin.setValue(128)
            self.lr_spin.setValue(0.0005)
            self.amp_chk.setChecked(True)
            self.early_stop_chk.setChecked(True)
            self.early_stop_spin.setValue(12)
            for k, chk in self.aug_checks.items():
                chk.setChecked(k in {"random_rotation", "random_affine", "random_crop", "random_erasing", "mixup", "label_smoothing"})

    def _on_optuna_toggled(self, checked):
        enabled = bool(checked) and optuna is not None
        if hasattr(self, "optuna_lr_range_edit"):
            self.optuna_lr_range_edit.setEnabled(enabled)
        if hasattr(self, "optuna_batch_range_edit"):
            self.optuna_batch_range_edit.setEnabled(enabled)
        if hasattr(self, "optuna_trials_spin"):
            self.optuna_trials_spin.setEnabled(enabled)
        if hasattr(self, "optuna_start_btn"):
            self.optuna_start_btn.setEnabled(enabled)
        if hasattr(self, "lr_spin"):
            self.lr_spin.setEnabled(not enabled)
        if hasattr(self, "batch_spin"):
            self.batch_spin.setEnabled(not enabled)

    def _start_optuna_search(self):
        if optuna is None:
            QMessageBox.information(self, "提示", "未安装 optuna，请先执行: pip install optuna")
            return
        if self.worker._is_running or self._queue_running:
            QMessageBox.information(self, "提示", "请先等待当前训练/队列结束。")
            return
        cfg = self._collect_config()
        err = self._validate_config(cfg)
        if err:
            QMessageBox.warning(self, "配置错误", err)
            return
        cfg["optuna_enabled"] = True
        self._save_last_config(cfg)
        self.optuna_start_btn.setEnabled(False)
        self.start_queue_btn.setEnabled(False)
        self.add_queue_btn.setEnabled(False)
        self.clear_queue_btn.setEnabled(False)
        self._append_log("=== 开始超参数搜索（Optuna） ===")
        self.trigger_optuna.emit(cfg)

    def _on_optuna_finished(self, payload):
        self._refresh_tensorboard_log_dirs()
        self.optuna_start_btn.setEnabled(self.optuna_enable_chk.isChecked() and optuna is not None)
        self.start_queue_btn.setEnabled(True)
        self.add_queue_btn.setEnabled(True)
        self.clear_queue_btn.setEnabled(True)
        if not isinstance(payload, dict):
            self._set_status("超参数搜索结束。")
            return
        ok = bool(payload.get("ok"))
        msg = str(payload.get("message", "超参数搜索结束。"))
        self._set_status(msg)
        if not ok:
            self._append_log(f"[optuna] {msg}")
            QMessageBox.warning(self, "超参数搜索", msg)
            return
        best_value = float(payload.get("best_value", 0.0))
        best_params = payload.get("best_params", {})
        self._append_log(f"[optuna] best_value={best_value:.4f}, best_params={best_params}")
        QMessageBox.information(
            self,
            "最佳参数组合",
            f"最佳验证指标: {best_value:.4f}\n最佳参数: {json.dumps(best_params, ensure_ascii=False)}",
        )

    def _collect_config(self):
        return {
            "train_mode": self.train_mode_combo.currentData() if hasattr(self, "train_mode_combo") else MODE_LOCAL,
            "script_path": self.script_edit.text().strip(),
            "python_exe": self.python_edit.text().strip(),
            "device_selection": self.device_combo.currentData() if hasattr(self, "device_combo") else "cpu",
            "net_dataset_source": self.net_source_combo.currentData() if hasattr(self, "net_source_combo") else "url_zip",
            "net_dataset_url": self.net_url_edit.text().strip() if hasattr(self, "net_url_edit") else "",
            "net_dataset_dir": self.net_dir_edit.text().strip() if hasattr(self, "net_dir_edit") else AI_DATASET_DIR,
            "train_data": self.train_data_edit.text().strip(),
            "val_split_enabled": self.val_split_chk.isChecked(),
            "val_split_ratio": self.val_split_spin.value(),
            "val_data": self.val_data_edit.text().strip(),
            "test_data": self.test_data_edit.text().strip(),
            "model_name": self.model_combo.currentText().strip(),
            "optimizer": self.optimizer_combo.currentText().strip(),
            "scheduler": self.scheduler_combo.currentText().strip(),
            "epochs": self.epochs_spin.value(),
            "batch_size": self.batch_spin.value(),
            "learning_rate": self.lr_spin.value(),
            "num_workers": self.workers_spin.value(),
            "seed": self.seed_spin.value(),
            "optuna_enabled": self.optuna_enable_chk.isChecked() if hasattr(self, "optuna_enable_chk") else False,
            "optuna_lr_range": self.optuna_lr_range_edit.text().strip() if hasattr(self, "optuna_lr_range_edit") else "",
            "optuna_batch_range": self.optuna_batch_range_edit.text().strip() if hasattr(self, "optuna_batch_range_edit") else "",
            "optuna_n_trials": self.optuna_trials_spin.value() if hasattr(self, "optuna_trials_spin") else 20,
            "mixed_precision": self.amp_chk.isChecked(),
            "early_stop": self.early_stop_chk.isChecked(),
            "early_stop_patience": self.early_stop_spin.value(),
            "augmentations": [k for k, chk in self.aug_checks.items() if chk.isChecked()],
            "pass_common_args": self.pass_args_chk.isChecked(),
            "extra_args": self.extra_args_edit.text().strip(),
            "transfer_backbone": self.transfer_backbone_combo.currentText().strip() if hasattr(self, "transfer_backbone_combo") else "resnet18",
            "transfer_input_size": self.transfer_input_spin.value() if hasattr(self, "transfer_input_spin") else 224,
            "transfer_pretrained": self.transfer_pretrained_chk.isChecked() if hasattr(self, "transfer_pretrained_chk") else True,
            "transfer_freeze_backbone": self.transfer_freeze_chk.isChecked() if hasattr(self, "transfer_freeze_chk") else True,
            "transfer_strategy": self.transfer_strategy_combo.currentText().strip() if hasattr(self, "transfer_strategy_combo") else "head_only",
            "preview_csv": self.preview_csv_edit.text().strip() if hasattr(self, "preview_csv_edit") else "",
            "preview_img_dir": self.preview_img_dir_edit.text().strip() if hasattr(self, "preview_img_dir_edit") else "",
            "preview_rows": self.preview_rows_spin.value() if hasattr(self, "preview_rows_spin") else 3,
            "preview_cols": self.preview_cols_spin.value() if hasattr(self, "preview_cols_spin") else 3,
            "infer_weight": self.infer_weight_edit.text().strip() if hasattr(self, "infer_weight_edit") else "",
            "infer_model_def": self.infer_model_def_edit.text().strip() if hasattr(self, "infer_model_def_edit") else "",
            "infer_model_class": self.infer_model_class_edit.text().strip() if hasattr(self, "infer_model_class_edit") else "Model",
            "infer_num_classes": self.infer_num_classes_spin.value() if hasattr(self, "infer_num_classes_spin") else 1000,
            "infer_input_size": self.infer_input_size_spin.value() if hasattr(self, "infer_input_size_spin") else 224,
            "infer_labels": self.infer_labels_edit.text().strip() if hasattr(self, "infer_labels_edit") else "",
            "infer_image": self.infer_image_edit.text().strip() if hasattr(self, "infer_image_edit") else "",
            "export_weight": self.export_weight_edit.text().strip() if hasattr(self, "export_weight_edit") else "",
            "export_model_def": self.export_model_def_edit.text().strip() if hasattr(self, "export_model_def_edit") else "",
            "export_model_class": self.export_model_class_edit.text().strip() if hasattr(self, "export_model_class_edit") else "Model",
            "export_input_shape": self.export_input_shape_edit.text().strip() if hasattr(self, "export_input_shape_edit") else "1,3,224,224",
            "export_opset": self.export_opset_spin.value() if hasattr(self, "export_opset_spin") else 13,
            "export_output": self.export_output_edit.text().strip() if hasattr(self, "export_output_edit") else "",
            "preset": self.preset_combo.currentData(),
        }

    def _validate_config(self, cfg):
        if not cfg["script_path"]:
            return "请先选择训练脚本。"
        if not os.path.isfile(cfg["script_path"]):
            return "训练脚本不存在。"
        mode = cfg.get("train_mode", MODE_LOCAL)
        if mode in (MODE_NET_DATASET, MODE_TRANSFER):
            if not cfg.get("net_dataset_dir"):
                return "请设置网络数据集下载目录。"
            if cfg.get("net_dataset_source") == "url_zip" and not cfg.get("net_dataset_url"):
                return "URL 数据集模式下，请填写数据集下载地址。"
        else:
            if not cfg["train_data"]:
                return "请设置训练集位置。"
            if not cfg["val_split_enabled"] and not cfg["val_data"]:
                return "请设置验证集位置，或勾选“从训练集随机划分验证集”。"
        return ""

    def _preview_config(self):
        cfg = self._collect_config()
        self._append_log("=== 配置预览 ===")
        self._append_log(json.dumps(cfg, ensure_ascii=False, indent=2))
        self._append_log("================")
        self._save_last_config(cfg)
        self._set_status("配置已预览并保存。")

    def _summarize_config(self, cfg):
        mode_text = {
            MODE_LOCAL: "本地",
            MODE_NET_DATASET: "网络集",
            MODE_TRANSFER: "迁移",
        }.get(cfg.get("train_mode"), "未知")
        return (
            f"{mode_text} | model={cfg.get('model_name')} | "
            f"lr={cfg.get('learning_rate')} | batch={cfg.get('batch_size')} | "
            f"epochs={cfg.get('epochs')}"
        )

    def _add_current_config_to_queue(self):
        if hasattr(self, "optuna_worker") and self.optuna_worker._is_running:
            QMessageBox.information(self, "提示", "超参数搜索进行中，暂不可加入队列。")
            return
        cfg = self._collect_config()
        err = self._validate_config(cfg)
        if err:
            QMessageBox.warning(self, "配置错误", err)
            return
        self._save_last_config(cfg)
        summary = self._summarize_config(cfg)
        task_id = self.queue_manager.add_task(cfg, summary)
        self._set_status(f"任务已加入队列: #{task_id}")

    def _clear_queue(self):
        if self._queue_running:
            QMessageBox.information(self, "提示", "队列运行中，无法清空。请先停止当前任务。")
            return
        self.queue_manager.clear()
        self._set_status("队列已清空。")

    def _start_queue(self):
        if hasattr(self, "optuna_worker") and self.optuna_worker._is_running:
            QMessageBox.information(self, "提示", "超参数搜索进行中，暂不可启动队列。")
            return
        if self.worker._is_running:
            QMessageBox.information(self, "提示", "已有任务在运行。")
            return
        task = self.queue_manager.next_waiting_task()
        if task is None:
            QMessageBox.information(self, "提示", "队列为空，或没有等待中的任务。")
            return
        self._queue_running = True
        self._queue_stop_requested = False
        self._run_task(task)

    def _run_task(self, task):
        self._running_task_id = task["id"]
        self.queue_manager.set_status(task["id"], TaskQueueManager.STATUS_RUNNING, "")
        self.stop_btn.setEnabled(True)
        self.add_queue_btn.setEnabled(False)
        self.start_queue_btn.setEnabled(False)
        self.clear_queue_btn.setEnabled(False)
        self._append_log(f"\n=== 开始任务 #{task['id']} ===")
        self._append_log(task["summary"])
        self._reset_monitor_data()
        self._set_status(f"任务 #{task['id']} 运行中...")
        task_cfg = dict(task["config"])
        task_cfg["_task_id"] = str(task["id"])
        self.trigger_train.emit(task_cfg)

    def _stop_train(self):
        self.trigger_train_stop.emit()
        self._queue_stop_requested = True
        self.stop_btn.setEnabled(False)
        self._set_status("正在停止训练...")

    def _on_train_finished(self, message):
        self._refresh_tensorboard_log_dirs()
        done_ok = ("训练任务完成" in message) and ("退出码" not in message)
        if self._running_task_id is not None:
            self.queue_manager.set_status(
                self._running_task_id,
                TaskQueueManager.STATUS_DONE if done_ok else TaskQueueManager.STATUS_FAILED,
                message,
            )
            self._append_log(f"=== 任务 #{self._running_task_id} 结束: {message} ===")
            self._running_task_id = None
        self.stop_btn.setEnabled(False)
        self.add_queue_btn.setEnabled(True)
        self.clear_queue_btn.setEnabled(True)
        if self._queue_running:
            if self._queue_stop_requested:
                self._queue_running = False
                self._queue_stop_requested = False
                self.start_queue_btn.setEnabled(True)
                self._set_status(f"队列已停止。最后状态: {message}")
                return
            next_task = self.queue_manager.next_waiting_task()
            if next_task is not None:
                self._run_task(next_task)
                return
            self._queue_running = False
            self._queue_stop_requested = False
            self.start_queue_btn.setEnabled(True)
            self._set_status(f"队列执行完毕。最后状态: {message}")
            return
        self.start_queue_btn.setEnabled(True)
        self._set_status(message)

    def _append_log(self, line):
        self.log_text.append(line)

    def _set_infer_image(self, path):
        if not path:
            return
        self._inference_image_path = path
        self.infer_image_edit.setText(path)
        self.infer_drop_label.setText(f"已选择图片:\n{os.path.basename(path)}")

    def _pick_infer_image(self):
        path, _ = QFileDialog.getOpenFileName(
            self,
            "选择推理图片",
            self.infer_image_edit.text().strip() or "",
            "Images (*.png *.jpg *.jpeg *.bmp *.webp);;All Files (*)",
        )
        if path:
            self._set_infer_image(path)

    def _find_latest_weight_file(self):
        latest_path = ""
        latest_ts = -1.0
        for base, _, files in os.walk(AI_TRAINER_DIR):
            for name in files:
                low = name.lower()
                if not (low.endswith(".pt") or low.endswith(".pth")):
                    continue
                path = os.path.join(base, name)
                try:
                    ts = os.path.getmtime(path)
                except Exception:
                    continue
                if ts > latest_ts:
                    latest_ts = ts
                    latest_path = path
        return latest_path

    def _auto_find_latest_weight(self, silent=False):
        path = self._find_latest_weight_file()
        if path:
            self.infer_weight_edit.setText(path)
            if not silent:
                self._set_status(f"已自动找到最新权重: {os.path.basename(path)}")
        elif not silent:
            QMessageBox.information(self, "提示", "未找到 .pt/.pth 权重文件。")

    def _collect_inference_config(self):
        return {
            "weight_path": self.infer_weight_edit.text().strip(),
            "model_def_path": self.infer_model_def_edit.text().strip(),
            "model_class_name": self.infer_model_class_edit.text().strip() or "Model",
            "num_classes": self.infer_num_classes_spin.value(),
            "input_size": self.infer_input_size_spin.value(),
            "labels_path": self.infer_labels_edit.text().strip(),
            "image_path": self.infer_image_edit.text().strip(),
        }

    def _start_inference(self):
        cfg = self._collect_inference_config()
        if not cfg["weight_path"] or not os.path.isfile(cfg["weight_path"]):
            QMessageBox.warning(self, "推理错误", "请先选择有效权重文件。")
            return
        if not cfg["model_def_path"] or not os.path.isfile(cfg["model_def_path"]):
            QMessageBox.warning(self, "推理错误", "请先选择模型定义文件。")
            return
        if not cfg["image_path"] or not os.path.isfile(cfg["image_path"]):
            QMessageBox.warning(self, "推理错误", "请先选择有效图片。")
            return
        self.infer_run_btn.setEnabled(False)
        self._set_status("准备执行推理...")
        self.trigger_infer.emit(cfg)

    def _on_infer_result(self, result):
        if not isinstance(result, dict):
            return
        pred_label = str(result.get("pred_label", "-"))
        pred_idx = result.get("pred_index", "-")
        conf = float(result.get("confidence", 0.0))
        self.infer_result_label.setText(f"预测类别: {pred_label} (#{pred_idx})")
        self.infer_conf_label.setText(f"置信度: {conf:.2f}%")

        top3 = result.get("top3", [])
        self.infer_top3_table.setRowCount(len(top3))
        for row, item in enumerate(top3):
            label = str(item.get("label", ""))
            prob = float(item.get("prob", 0.0)) * 100.0
            self.infer_top3_table.setItem(row, 0, QTableWidgetItem(label))
            self.infer_top3_table.setItem(row, 1, QTableWidgetItem(f"{prob:.2f}%"))
            bar = QProgressBar()
            bar.setRange(0, 10000)
            bar.setValue(max(0, min(10000, int(prob * 100))))
            bar.setFormat(f"{prob:.2f}%")
            self.infer_top3_table.setCellWidget(row, 2, bar)

    def _on_infer_finished(self, message):
        self.infer_run_btn.setEnabled(True)
        self._set_status(message)

    def _build_monitor_plots(self, layout):
        try:
            import pyqtgraph as pg

            self._pg = pg
            pg.setConfigOptions(antialias=True)
            plots_row = QHBoxLayout()
            plots_row.setSpacing(10)

            self.loss_plot = pg.PlotWidget()
            self.loss_plot.setTitle("Loss (Train/Val)")
            self.loss_plot.showGrid(x=True, y=True, alpha=0.25)
            self.loss_plot.setLabel("bottom", "Epoch")
            self.loss_plot.setLabel("left", "Loss")
            self.loss_plot.addLegend()
            self.loss_train_curve = self.loss_plot.plot([], [], pen=pg.mkPen("#42A5F5", width=2), name="Train Loss")
            self.loss_val_curve = self.loss_plot.plot([], [], pen=pg.mkPen("#EF5350", width=2), name="Val Loss")
            plots_row.addWidget(self.loss_plot, 1)

            self.acc_plot = pg.PlotWidget()
            self.acc_plot.setTitle("Accuracy (Train/Val)")
            self.acc_plot.showGrid(x=True, y=True, alpha=0.25)
            self.acc_plot.setLabel("bottom", "Epoch")
            self.acc_plot.setLabel("left", "Accuracy %")
            self.acc_plot.addLegend()
            self.acc_train_curve = self.acc_plot.plot([], [], pen=pg.mkPen("#66BB6A", width=2), name="Train Acc")
            self.acc_val_curve = self.acc_plot.plot([], [], pen=pg.mkPen("#AB47BC", width=2), name="Val Acc")
            plots_row.addWidget(self.acc_plot, 1)

            layout.addLayout(plots_row)
            self._plot_ready = True
        except Exception:
            hint = QLabel("未安装 pyqtgraph，无法显示实时曲线。请执行: pip install pyqtgraph")
            hint.setStyleSheet("color:#666; font-size:12px;")
            layout.addWidget(hint)
            self._plot_ready = False

    def _reset_monitor_data(self):
        self._epochs = []
        self._train_loss = []
        self._val_loss = []
        self._train_acc = []
        self._val_acc = []
        self._epoch_index = {}
        if self._plot_ready:
            self.loss_train_curve.setData([], [])
            self.loss_val_curve.setData([], [])
            self.acc_train_curve.setData([], [])
            self.acc_val_curve.setData([], [])

    def _on_metric_update(self, payload):
        if not isinstance(payload, dict):
            return
        epoch = payload.get("epoch")
        if epoch is None:
            return
        try:
            epoch = int(epoch)
        except Exception:
            return

        if epoch not in self._epoch_index:
            idx = len(self._epochs)
            self._epoch_index[epoch] = idx
            self._epochs.append(epoch)
            self._train_loss.append(float("nan"))
            self._val_loss.append(float("nan"))
            self._train_acc.append(float("nan"))
            self._val_acc.append(float("nan"))
        else:
            idx = self._epoch_index[epoch]

        if "train_loss" in payload:
            self._train_loss[idx] = float(payload["train_loss"])
        if "val_loss" in payload:
            self._val_loss[idx] = float(payload["val_loss"])
        if "train_acc" in payload:
            self._train_acc[idx] = float(payload["train_acc"])
        if "val_acc" in payload:
            self._val_acc[idx] = float(payload["val_acc"])

        if self._plot_ready:
            x = self._epochs
            self.loss_train_curve.setData(x, self._train_loss)
            self.loss_val_curve.setData(x, self._val_loss)
            self.acc_train_curve.setData(x, self._train_acc)
            self.acc_val_curve.setData(x, self._val_acc)

    def _refresh_queue_table(self):
        tasks = self.queue_manager.tasks
        self.queue_table.setUpdatesEnabled(False)
        self.queue_table.setRowCount(len(tasks))
        for row, task in enumerate(tasks):
            id_item = QTableWidgetItem(f"#{task['id']}")
            summary_item = QTableWidgetItem(task.get("summary", ""))
            status_text = task.get("status", "")
            if task.get("message"):
                status_text = f"{status_text} | {task.get('message')}"
            status_item = QTableWidgetItem(status_text)

            self.queue_table.setItem(row, 0, id_item)
            self.queue_table.setItem(row, 1, summary_item)
            self.queue_table.setItem(row, 2, status_item)
        self.queue_table.setUpdatesEnabled(True)

    @staticmethod
    def _parse_number_list(text, as_int=False):
        values = []
        for part in str(text or "").replace(";", ",").split(","):
            p = part.strip()
            if not p:
                continue
            try:
                v = int(p) if as_int else float(p)
                values.append(v)
            except Exception:
                continue
        return values

    def _generate_grid_tasks(self):
        cfg = self._collect_config()
        err = self._validate_config(cfg)
        if err:
            QMessageBox.warning(self, "配置错误", err)
            return

        lr_text, ok = QInputDialog.getText(
            self,
            "学习率网格",
            "输入学习率列表（逗号分隔）:",
            text=str(cfg.get("learning_rate", 0.0008)),
        )
        if not ok:
            return
        bs_text, ok = QInputDialog.getText(
            self,
            "Batch网格",
            "输入 Batch Size 列表（逗号分隔）:",
            text=str(cfg.get("batch_size", 128)),
        )
        if not ok:
            return

        lr_list = self._parse_number_list(lr_text, as_int=False)
        bs_list = self._parse_number_list(bs_text, as_int=True)
        if not lr_list or not bs_list:
            QMessageBox.warning(self, "输入无效", "学习率或Batch列表不能为空，且需为数字。")
            return

        count = 0
        for lr, bs in itertools.product(lr_list, bs_list):
            item_cfg = dict(cfg)
            item_cfg["learning_rate"] = float(lr)
            item_cfg["batch_size"] = int(bs)
            summary = self._summarize_config(item_cfg) + " [grid]"
            self.queue_manager.add_task(item_cfg, summary)
            count += 1

        self._save_last_config(cfg)
        self._set_status(f"网格任务已加入队列: {count} 个组合")

    def _set_status(self, text):
        self.status_label.setText(text)

    def _save_last_config(self, cfg):
        try:
            os.makedirs(AI_TRAINER_DIR, exist_ok=True)
            with open(AI_TRAINER_LAST_CONFIG, "w", encoding="utf-8") as f:
                json.dump(cfg, f, ensure_ascii=False, indent=2)
        except Exception:
            pass

    def _apply_config_dict(self, cfg):
        if not isinstance(cfg, dict):
            return
        mode = cfg.get("train_mode", MODE_LOCAL)
        for i in range(self.train_mode_combo.count()):
            if self.train_mode_combo.itemData(i) == mode:
                self.train_mode_combo.setCurrentIndex(i)
                break
        self.script_edit.setText(str(cfg.get("script_path", "")))
        self.python_edit.setText(str(cfg.get("python_exe", sys.executable)))
        selected_device = str(cfg.get("device_selection", "cpu"))
        for i in range(self.device_combo.count()):
            if str(self.device_combo.itemData(i)) == selected_device:
                self.device_combo.setCurrentIndex(i)
                break
        src = cfg.get("net_dataset_source", "url_zip")
        for i in range(self.net_source_combo.count()):
            if self.net_source_combo.itemData(i) == src:
                self.net_source_combo.setCurrentIndex(i)
                break
        self.net_url_edit.setText(str(cfg.get("net_dataset_url", "")))
        self.net_dir_edit.setText(str(cfg.get("net_dataset_dir", AI_DATASET_DIR)))
        self.train_data_edit.setText(str(cfg.get("train_data", "")))
        self.val_split_chk.setChecked(bool(cfg.get("val_split_enabled", True)))
        self.val_split_spin.setValue(float(cfg.get("val_split_ratio", 0.10)))
        self.val_data_edit.setText(str(cfg.get("val_data", "")))
        self.test_data_edit.setText(str(cfg.get("test_data", "")))
        self.model_combo.setCurrentText(str(cfg.get("model_name", "MNISTCNN")))
        self.optimizer_combo.setCurrentText(str(cfg.get("optimizer", "Adam")))
        self.scheduler_combo.setCurrentText(str(cfg.get("scheduler", "ReduceLROnPlateau")))
        self.epochs_spin.setValue(int(cfg.get("epochs", 20)))
        self.batch_spin.setValue(int(cfg.get("batch_size", 128)))
        self.lr_spin.setValue(float(cfg.get("learning_rate", 0.0008)))
        self.optuna_enable_chk.setChecked(bool(cfg.get("optuna_enabled", False)) and optuna is not None)
        self.optuna_lr_range_edit.setText(str(cfg.get("optuna_lr_range", "0.0001-0.01")))
        self.optuna_batch_range_edit.setText(str(cfg.get("optuna_batch_range", "32-256")))
        self.optuna_trials_spin.setValue(int(cfg.get("optuna_n_trials", 20)))
        self.workers_spin.setValue(int(cfg.get("num_workers", 4)))
        self.seed_spin.setValue(int(cfg.get("seed", 4)))
        self.amp_chk.setChecked(bool(cfg.get("mixed_precision", True)))
        self.early_stop_chk.setChecked(bool(cfg.get("early_stop", True)))
        self.early_stop_spin.setValue(int(cfg.get("early_stop_patience", 7)))
        aug_set = set(cfg.get("augmentations", []))
        for k, chk in self.aug_checks.items():
            chk.setChecked(k in aug_set)
        self.pass_args_chk.setChecked(bool(cfg.get("pass_common_args", False)))
        self.extra_args_edit.setText(str(cfg.get("extra_args", "")))
        self.transfer_backbone_combo.setCurrentText(str(cfg.get("transfer_backbone", "resnet18")))
        self.transfer_input_spin.setValue(int(cfg.get("transfer_input_size", 224)))
        self.transfer_pretrained_chk.setChecked(bool(cfg.get("transfer_pretrained", True)))
        self.transfer_freeze_chk.setChecked(bool(cfg.get("transfer_freeze_backbone", True)))
        self.transfer_strategy_combo.setCurrentText(str(cfg.get("transfer_strategy", "head_only")))
        self.preview_csv_edit.setText(str(cfg.get("preview_csv", "")))
        self.preview_img_dir_edit.setText(str(cfg.get("preview_img_dir", "")))
        self.preview_rows_spin.setValue(int(cfg.get("preview_rows", 3)))
        self.preview_cols_spin.setValue(int(cfg.get("preview_cols", 3)))
        self.infer_weight_edit.setText(str(cfg.get("infer_weight", "")))
        self.infer_model_def_edit.setText(str(cfg.get("infer_model_def", "")))
        self.infer_model_class_edit.setText(str(cfg.get("infer_model_class", "Model")))
        self.infer_num_classes_spin.setValue(int(cfg.get("infer_num_classes", 1000)))
        self.infer_input_size_spin.setValue(int(cfg.get("infer_input_size", 224)))
        self.infer_labels_edit.setText(str(cfg.get("infer_labels", "")))
        self.export_weight_edit.setText(str(cfg.get("export_weight", "")))
        self.export_model_def_edit.setText(str(cfg.get("export_model_def", "")))
        self.export_model_class_edit.setText(str(cfg.get("export_model_class", "Model")))
        self.export_input_shape_edit.setText(str(cfg.get("export_input_shape", "1,3,224,224")))
        self.export_opset_spin.setValue(int(cfg.get("export_opset", 13)))
        self.export_output_edit.setText(str(cfg.get("export_output", "")))
        infer_image = str(cfg.get("infer_image", "")).strip()
        if infer_image:
            self._set_infer_image(infer_image)
        preset = cfg.get("preset", "custom")
        for i in range(self.preset_combo.count()):
            if self.preset_combo.itemData(i) == preset:
                self.preset_combo.setCurrentIndex(i)
                break
        self._on_val_split_toggled(self.val_split_chk.isChecked())
        self._on_net_source_changed(0)
        self._on_train_mode_changed(0)
        self._on_optuna_toggled(self.optuna_enable_chk.isChecked())

    def _load_last_config(self):
        if not os.path.isfile(AI_TRAINER_LAST_CONFIG):
            return
        try:
            with open(AI_TRAINER_LAST_CONFIG, "r", encoding="utf-8") as f:
                cfg = json.load(f)
            self._apply_config_dict(cfg)
        except Exception:
            pass
