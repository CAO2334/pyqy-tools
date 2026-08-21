import datetime
import hashlib
import html as html_lib
import json
import os
import random
import re
import time
import uuid
from collections import deque
from html.parser import HTMLParser
from urllib.robotparser import RobotFileParser
from urllib.parse import parse_qs, urlencode, urljoin, urlparse, urlunparse

import requests
from PyQt6.QtCore import QObject, QThread, Qt, pyqtSignal, pyqtSlot
from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QFrame,
    QLineEdit, QTextEdit, QComboBox, QSpinBox, QMessageBox, QCheckBox, QInputDialog, QTabWidget,
    QStackedWidget, QTreeWidget, QTreeWidgetItem, QTableWidget, QTableWidgetItem, QTextBrowser, QHeaderView
)
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtCore import QUrl

from .config_manager import DATA_DIR
from .shell_gateway import ShellGateway

MODE_STATIC = "static"
MODE_DYNAMIC = "dynamic"
METHOD_GET = "GET"
METHOD_POST = "POST"
FEATURE_MODE_WEB = "web_info"
FEATURE_MODE_DOWNLOAD = "download_only"
FEATURE_MODE_NGA = "nga_export"

CRAWLER_DATA_DIR = os.path.join(DATA_DIR, "crawler")
CRAWLER_HISTORY_DIR = os.path.join(CRAWLER_DATA_DIR, "history")
CRAWLER_TEMPLATE_FILE = os.path.join(CRAWLER_DATA_DIR, "task_templates.json")
CRAWLER_DOWNLOAD_DIR = os.path.join(CRAWLER_DATA_DIR, "downloads")
CRAWLER_NGA_EXPORT_DIR = os.path.join(CRAWLER_DATA_DIR, "nga_exports")
CRAWLER_MAX_HISTORY = 80


def get_feature():
    return {
        "name": "网页爬虫",
        "widget": WebCrawlerWidget,
        "category": "工具集",
        "icon": "assets/icons/web_crawler.png",
    }


class HTMLInfoParser(HTMLParser):
    def __init__(self, max_text_len=12000, max_links=300):
        super().__init__()
        self.max_text_len = max_text_len
        self.max_links = max_links
        self.in_title = False
        self.in_script = False
        self.in_style = False
        self.in_h1 = False

        self.title = ""
        self.meta_description = ""
        self.h1_list = []
        self.links = []
        self._link_set = set()
        self._text_parts = []
        self._text_len = 0

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        attrs_dict = dict(attrs)

        if tag == "title":
            self.in_title = True
        elif tag == "script":
            self.in_script = True
        elif tag == "style":
            self.in_style = True
        elif tag == "h1":
            self.in_h1 = True
        elif tag == "meta":
            name = (attrs_dict.get("name") or "").lower()
            if name == "description" and not self.meta_description:
                self.meta_description = attrs_dict.get("content", "")
        elif tag == "a":
            href = attrs_dict.get("href", "")
            if href and len(self.links) < self.max_links and href not in self._link_set:
                self._link_set.add(href)
                self.links.append(href)

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag == "title":
            self.in_title = False
        elif tag == "script":
            self.in_script = False
        elif tag == "style":
            self.in_style = False
        elif tag == "h1":
            self.in_h1 = False

    def handle_data(self, data):
        text = data.strip()
        if not text:
            return

        if self.in_title and not self.title:
            self.title = text

        if self.in_h1:
            if len(self.h1_list) < 20:
                self.h1_list.append(text)

        if self.in_script or self.in_style:
            return

        if self._text_len < self.max_text_len:
            self._text_parts.append(text)
            self._text_len += len(text)

    def get_plain_text(self):
        text = " ".join(self._text_parts)
        if len(text) > self.max_text_len:
            return text[:self.max_text_len] + "..."
        return text


class CrawlerWorker(QObject):
    progress_update = pyqtSignal(str)
    result_ready = pyqtSignal(dict)
    finished = pyqtSignal(str)

    def __init__(self):
        super().__init__()
        self._is_running = False

    @pyqtSlot(dict)
    def start_new_task(self, config):
        if self._is_running:
            return
        self._is_running = True

        started_at = time.time()
        session = requests.Session()

        try:
            url = config.get("url", "").strip()
            if not url:
                self.finished.emit("错误: 目标网址不能为空。")
                return
            if not url.startswith(("http://", "https://")):
                url = "https://" + url

            mode = config.get("mode", MODE_STATIC)
            method = (config.get("method", METHOD_GET) or METHOD_GET).upper()
            timeout = max(3, int(config.get("timeout", 15)))
            dynamic_wait_ms = max(500, int(config.get("dynamic_wait_ms", 2500)))
            retries = max(0, min(5, int(config.get("retries", 1))))
            headers = config.get("headers", {})
            cookies = config.get("cookies", {})
            request_body = config.get("request_body", "")
            proxy = config.get("proxy", "").strip()
            include_links = bool(config.get("include_links", True))
            selector_rules = config.get("selectors", [])
            remove_selectors = config.get("remove_selectors", [])
            keep_tags = config.get("keep_tags", [])
            extract_download_links = bool(config.get("extract_download_links", False))
            download_exts = config.get("download_exts", [])
            extraction_engine = str(config.get("extraction_engine", "auto") or "auto").lower()
            feature_mode = str(config.get("feature_mode", FEATURE_MODE_WEB) or FEATURE_MODE_WEB)
            auto_download_enabled = bool(config.get("auto_download_enabled", False))
            auto_download_source = str(config.get("auto_download_source", "result_links") or "result_links")
            auto_download_url_pattern = str(config.get("auto_download_url_pattern", "") or "").strip()
            auto_download_start_id = int(config.get("auto_download_start_id", 1))
            auto_download_end_id = int(config.get("auto_download_end_id", 1))
            auto_download_node = str(config.get("auto_download_node", "") or "").strip()
            auto_download_interval_ms = max(500, int(config.get("auto_download_interval_ms", 2000)))
            auto_download_jitter_ms = max(0, int(config.get("auto_download_jitter_ms", 700)))
            auto_download_retries = max(0, min(5, int(config.get("auto_download_retries", 2))))
            auto_download_max_failures = max(1, min(20, int(config.get("auto_download_max_failures", 5))))
            auto_download_output_dir = str(config.get("auto_download_output_dir", "") or "").strip()
            nga_export_enabled = bool(config.get("nga_export_enabled", False))
            nga_target_uid = str(config.get("nga_target_uid", "") or "").strip()
            nga_target_user_kw = str(config.get("nga_target_user_kw", "") or "").strip()
            nga_page_start = max(1, int(config.get("nga_page_start", 1)))
            nga_page_end = max(0, int(config.get("nga_page_end", 0)))
            nga_collect_media = bool(config.get("nga_collect_media", True))
            max_depth = max(0, min(10, int(config.get("crawl_depth", 0))))
            follow_pattern_text = str(config.get("follow_pattern", "") or "").strip()
            try:
                follow_pattern = re.compile(follow_pattern_text) if follow_pattern_text else None
            except re.error as e:
                raise RuntimeError(f"链接跟随规则正则无效: {e}")

            proxies = None
            if proxy:
                proxy_url = proxy
                if not proxy_url.startswith(("http://", "https://", "socks5://")):
                    proxy_url = "http://" + proxy_url
                proxies = {"http": proxy_url, "https": proxy_url}

            session.headers.update(headers or {})
            if cookies:
                session.cookies.update(cookies)

            self.progress_update.emit(f"开始抓取: {url} (max_depth={max_depth})")

            need_page_fetch = (
                feature_mode == FEATURE_MODE_WEB
                or (feature_mode == FEATURE_MODE_DOWNLOAD and auto_download_source == "result_links")
            )
            queue = deque([(url, 0)])
            visited_urls = set()
            crawled_count = 0
            has_run_pattern_download = False

            while queue and self._is_running:
                current_url, current_depth = queue.popleft()
                if current_url in visited_urls:
                    continue
                visited_urls.add(current_url)
                crawled_count += 1
                page_started_at = time.time()
                self.progress_update.emit(f"抓取中[{crawled_count}] depth={current_depth}: {current_url}")

                html = ""
                final_url = current_url
                status_code = 0
                if need_page_fetch:
                    if mode == MODE_DYNAMIC:
                        html, final_url, status_code = self._fetch_dynamic_html(
                            url=current_url,
                            method=method,
                            request_body=request_body,
                            timeout=timeout,
                            wait_ms=dynamic_wait_ms,
                            headers=headers,
                            cookies=cookies,
                            proxy=proxy,
                        )
                    else:
                        response = self._request_with_retry(
                            session=session,
                            method=method,
                            url=current_url,
                            body=request_body,
                            timeout=timeout,
                            retries=retries,
                            proxies=proxies
                        )
                        final_url = response.url
                        status_code = response.status_code
                        response.encoding = response.encoding or response.apparent_encoding or "utf-8"
                        html = response.text

                advanced_extract = {
                    "processed_html": html or "",
                    "download_links": [],
                    "main_title": "",
                    "main_text": "",
                    "engine": extraction_engine,
                    "note": "",
                }
                parsed_html = html or ""
                main_text = ""
                parser = HTMLInfoParser()
                links = []
                discovered_links = []
                selector_data = {}
                plain_text = ""
                if need_page_fetch:
                    advanced_extract = self._advanced_extract(
                        html=html or "",
                        base_url=final_url,
                        remove_selectors=remove_selectors,
                        keep_tags=keep_tags,
                        extract_download_links=extract_download_links,
                        download_exts=download_exts,
                        extraction_engine=extraction_engine,
                    )
                    parsed_html = advanced_extract.get("processed_html") or (html or "")
                    main_text = (advanced_extract.get("main_text") or "").strip()

                    parser.feed(parsed_html)
                    plain_text = main_text if main_text else parser.get_plain_text()

                    for href in parser.links:
                        discovered_links.append(urljoin(final_url, href))
                    if include_links:
                        links = list(discovered_links)

                    selector_data = self._extract_by_selectors(parsed_html, final_url, selector_rules)

                enqueued_links = 0
                if need_page_fetch and current_depth < max_depth:
                    for link in discovered_links:
                        candidate = str(link).strip()
                        if not candidate or candidate in visited_urls:
                            continue
                        if follow_pattern and not follow_pattern.search(candidate):
                            continue
                        queue.append((candidate, current_depth + 1))
                        enqueued_links += 1

                # URL 模板模式只执行一次，避免深度抓取时重复下载同一批目标。
                should_run_download = bool(auto_download_enabled)
                if auto_download_source != "result_links":
                    if has_run_pattern_download:
                        should_run_download = False
                    else:
                        has_run_pattern_download = True
                auto_download = self._run_auto_download(
                    session=session,
                    base_url=final_url,
                    from_result_links=advanced_extract.get("download_links", []),
                    enabled=should_run_download,
                    source=auto_download_source,
                    url_pattern=auto_download_url_pattern,
                    start_id=auto_download_start_id,
                    end_id=auto_download_end_id,
                    node=auto_download_node,
                    interval_ms=auto_download_interval_ms,
                    jitter_ms=auto_download_jitter_ms,
                    retries=auto_download_retries,
                    max_failures=auto_download_max_failures,
                    output_dir=auto_download_output_dir,
                    headers=headers or {},
                    cookies=cookies or {},
                    proxy=proxy,
                    timeout=timeout,
                )
                nga_export = self._export_nga_posts_to_markdown(
                    session=session,
                    source_url=final_url,
                    enabled=nga_export_enabled,
                    target_uid=nga_target_uid,
                    target_user_kw=nga_target_user_kw,
                    page_start=nga_page_start,
                    page_end=nga_page_end,
                    collect_media=nga_collect_media,
                    timeout=timeout,
                    retries=retries,
                    proxies=proxies,
                )

                elapsed_ms = int((time.time() - page_started_at) * 1000)
                result = {
                    "feature_mode": feature_mode,
                    "mode": mode,
                    "method": method,
                    "url": current_url,
                    "final_url": final_url,
                    "status_code": status_code,
                    "title": parser.title,
                    "meta_description": parser.meta_description,
                    "h1_list": parser.h1_list,
                    "text_excerpt": plain_text,
                    "links": links,
                    "links_count": len(links),
                    "html_length": len(html or ""),
                    "selector_data": selector_data,
                    "advanced_extract": {
                        "engine": advanced_extract.get("engine", extraction_engine),
                        "remove_selectors": remove_selectors,
                        "keep_tags": keep_tags,
                        "extract_download_links": extract_download_links,
                        "download_exts": download_exts,
                        "download_links": advanced_extract.get("download_links", []),
                        "download_links_count": len(advanced_extract.get("download_links", [])),
                        "main_title": advanced_extract.get("main_title", ""),
                        "main_text_length": len(main_text),
                        "processing_note": advanced_extract.get("note", ""),
                    },
                    "auto_download": auto_download,
                    "nga_export": nga_export,
                    "crawl": {
                        "seed_url": url,
                        "current_depth": current_depth,
                        "max_depth": max_depth,
                        "visited_count": len(visited_urls),
                        "queue_size": len(queue),
                        "enqueued_links": enqueued_links,
                        "follow_pattern": follow_pattern_text,
                    },
                    "elapsed_ms": elapsed_ms,
                    "fetched_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                }
                self.result_ready.emit(result)

            total_ms = int((time.time() - started_at) * 1000)
            if not self._is_running:
                self.finished.emit(f"任务已停止。已抓取 {crawled_count} 页，耗时 {total_ms}ms。")
            else:
                self.finished.emit(f"抓取完成。共抓取 {crawled_count} 页，耗时 {total_ms}ms。")
        except Exception as e:
            self.finished.emit(f"抓取失败: {e}")
        finally:
            # 自动清理：释放会话资源
            try:
                session.close()
            except Exception:
                pass
            self._is_running = False

    def _request_with_retry(self, session, method, url, body, timeout, retries, proxies):
        last_error = None
        for attempt in range(retries + 1):
            try:
                payload = None
                json_payload = None
                if method == METHOD_POST and body:
                    parsed_json = self._try_parse_json(body)
                    if parsed_json is not None:
                        json_payload = parsed_json
                    else:
                        payload = body

                if method == METHOD_POST:
                    return session.post(
                        url,
                        data=payload,
                        json=json_payload,
                        timeout=timeout,
                        proxies=proxies,
                        allow_redirects=True
                    )
                return session.get(url, timeout=timeout, proxies=proxies, allow_redirects=True)
            except Exception as e:
                last_error = e
                if attempt < retries:
                    self.progress_update.emit(f"请求失败，正在重试({attempt + 1}/{retries})...")
                else:
                    raise last_error

    def _fetch_dynamic_html(self, url, method, request_body, timeout, wait_ms, headers, cookies, proxy):
        # 优先 Playwright（更稳定），不可用时回退 Selenium。
        playwright_error = None
        try:
            from playwright.sync_api import sync_playwright

            with sync_playwright() as p:
                launch_kwargs = {"headless": True}
                if proxy:
                    proxy_url = proxy if proxy.startswith(("http://", "https://", "socks5://")) else f"http://{proxy}"
                    launch_kwargs["proxy"] = {"server": proxy_url}

                browser = p.chromium.launch(**launch_kwargs)
                context_args = {
                    "ignore_https_errors": True,
                    "extra_http_headers": headers or {},
                }
                context = browser.new_context(**context_args)

                if cookies:
                    cookie_items = []
                    for key, value in cookies.items():
                        cookie_items.append({
                            "name": key,
                            "value": str(value),
                            "url": url
                        })
                    if cookie_items:
                        context.add_cookies(cookie_items)

                page = context.new_page()
                if method == METHOD_POST:
                    post_data = request_body if isinstance(request_body, str) else str(request_body)
                    page.goto(url, wait_until="domcontentloaded", timeout=timeout * 1000)
                    page.evaluate(
                        """async ({targetUrl, bodyText}) => {
                            await fetch(targetUrl, {
                                method: 'POST',
                                headers: {'Content-Type': 'application/json'},
                                body: bodyText
                            });
                        }""",
                        {"targetUrl": url, "bodyText": post_data}
                    )
                else:
                    page.goto(url, wait_until="domcontentloaded", timeout=timeout * 1000)
                page.wait_for_timeout(wait_ms)
                final_url = page.url
                html = page.content()
                status_code = 200

                page.close()
                context.close()
                browser.close()
                return html, final_url, status_code
        except Exception as e:
            playwright_error = str(e)

        try:
            from selenium import webdriver
            from selenium.webdriver.chrome.options import Options as ChromeOptions

            options = ChromeOptions()
            options.add_argument("--headless=new")
            options.add_argument("--disable-gpu")
            options.add_argument("--no-sandbox")
            options.add_argument("--disable-dev-shm-usage")
            if proxy:
                proxy_url = proxy if proxy.startswith(("http://", "https://", "socks5://")) else f"http://{proxy}"
                options.add_argument(f"--proxy-server={proxy_url}")

            driver = webdriver.Chrome(options=options)
            try:
                driver.set_page_load_timeout(timeout)
                driver.get(url)
                time.sleep(wait_ms / 1000.0)
                html = driver.page_source
                final_url = driver.current_url
                return html, final_url, 200
            finally:
                driver.quit()
        except Exception as e:
            raise RuntimeError(
                f"动态抓取失败。Playwright错误: {playwright_error or '不可用'}；Selenium错误: {e}"
            )

    def _extract_by_selectors(self, html, base_url, selector_rules):
        if not selector_rules:
            return {}
        try:
            from bs4 import BeautifulSoup
        except Exception:
            return {"_error": "未安装 bs4，无法执行 CSS 选择器抽取。"}

        soup = BeautifulSoup(html or "", "html.parser")
        extracted = {}
        for rule in selector_rules:
            field = rule.get("field")
            selector = rule.get("selector")
            extract_mode = (rule.get("extract") or "text").lower()
            attr = (rule.get("attr") or "").strip()
            if not field or not selector:
                continue

            nodes = soup.select(selector)
            values = []
            for node in nodes[:20]:
                if extract_mode == "html":
                    value = str(node)
                elif extract_mode == "attr":
                    value = node.get(attr, "") if attr else ""
                    if attr in ("href", "src") and value:
                        value = urljoin(base_url, value)
                else:
                    value = node.get_text(" ", strip=True)
                if value is not None and str(value).strip():
                    values.append(str(value).strip())
            extracted[field] = values
        return extracted

    def _advanced_extract(
        self,
        html,
        base_url,
        remove_selectors,
        keep_tags,
        extract_download_links,
        download_exts,
        extraction_engine,
    ):
        result = {
            "processed_html": html or "",
            "download_links": [],
            "main_title": "",
            "main_text": "",
            "engine": "bs4",
            "note": "",
        }
        need_bs4 = bool(remove_selectors or keep_tags or extract_download_links)
        main_title, main_text, engine_used = self._extract_main_content(html or "", extraction_engine)
        if main_title:
            result["main_title"] = main_title
        if main_text:
            result["main_text"] = main_text
        if engine_used:
            result["engine"] = engine_used
        if not need_bs4:
            return result

        try:
            from bs4 import BeautifulSoup
        except Exception:
            result["note"] = "未安装 bs4，已跳过高级提取。"
            return result

        soup = BeautifulSoup(html or "", "html.parser")

        for selector in remove_selectors or []:
            try:
                for node in soup.select(selector):
                    node.decompose()
            except Exception:
                continue

        keep_tag_set = {str(tag).strip().lower() for tag in (keep_tags or []) if str(tag).strip()}
        if keep_tag_set:
            protected_names = {"html", "head", "body"}
            for tag in list(soup.find_all(True)):
                name = (tag.name or "").lower()
                if name in protected_names:
                    continue
                if name in keep_tag_set:
                    continue
                try:
                    tag.unwrap()
                except Exception:
                    pass

        if extract_download_links:
            links = []
            link_set = set()
            exts = self._normalize_exts(download_exts)
            link_nodes = []
            link_nodes.extend(soup.select("a[href]"))
            link_nodes.extend(soup.select("source[src]"))
            link_nodes.extend(soup.select("video[src]"))
            link_nodes.extend(soup.select("audio[src]"))
            link_nodes.extend(soup.select("link[href]"))
            for node in link_nodes:
                href = (node.get("href") or node.get("src") or "").strip()
                if not href:
                    continue
                full_url = urljoin(base_url, href)
                if not self._is_download_link(full_url, exts):
                    continue
                if full_url in link_set:
                    continue
                link_set.add(full_url)
                links.append(full_url)
                if len(links) >= 500:
                    break
            result["download_links"] = links

        result["processed_html"] = str(soup)
        return result

    def _extract_main_content(self, html, extraction_engine):
        text = ""
        title = ""
        engine = "html_parser"
        engine_order = []
        mode = (extraction_engine or "auto").lower()
        if mode in ("trafilatura", "readability", "bs4"):
            engine_order = [mode]
        else:
            engine_order = ["trafilatura", "readability", "bs4"]

        for name in engine_order:
            if name == "trafilatura":
                try:
                    import trafilatura
                    extracted = trafilatura.extract(
                        html,
                        include_comments=False,
                        include_tables=False,
                        output_format="txt",
                        favor_precision=True,
                    )
                    if extracted and extracted.strip():
                        text = extracted.strip()
                        title = (trafilatura.extract_metadata(html).title or "").strip() if hasattr(trafilatura, "extract_metadata") else ""
                        engine = "trafilatura"
                        break
                except Exception:
                    pass
            elif name == "readability":
                try:
                    from readability import Document
                    from bs4 import BeautifulSoup

                    doc = Document(html)
                    title = (doc.short_title() or "").strip()
                    summary_html = doc.summary(html_partial=True)
                    soup = BeautifulSoup(summary_html, "html.parser")
                    text = soup.get_text(" ", strip=True)
                    if text:
                        engine = "readability"
                        break
                except Exception:
                    pass
            elif name == "bs4":
                try:
                    from bs4 import BeautifulSoup
                    soup = BeautifulSoup(html, "html.parser")
                    if not title and soup.title and soup.title.string:
                        title = soup.title.string.strip()
                    text = soup.get_text(" ", strip=True)
                    if text:
                        engine = "bs4"
                        break
                except Exception:
                    pass

        if len(text) > 40000:
            text = text[:40000] + "..."
        return title, text, engine

    @staticmethod
    def _normalize_exts(exts):
        normalized = set()
        for ext in exts or []:
            item = str(ext).strip().lower()
            if not item:
                continue
            if not item.startswith("."):
                item = "." + item
            normalized.add(item)
        return normalized

    @staticmethod
    def _is_download_link(url, exts):
        lowered = (url or "").split("?", 1)[0].split("#", 1)[0].lower()
        if not lowered:
            return False
        if not exts:
            default_exts = {
                ".zip", ".rar", ".7z", ".tar", ".gz", ".bz2", ".xz",
                ".pdf", ".epub", ".doc", ".docx", ".xls", ".xlsx",
                ".mp3", ".flac", ".wav", ".m4a", ".aac",
                ".mp4", ".mkv", ".avi", ".mov", ".webm",
                ".exe", ".msi", ".apk", ".dmg",
            }
            exts = default_exts
        for ext in exts:
            if lowered.endswith(ext):
                return True
        return False

    def _run_auto_download(
        self,
        session,
        base_url,
        from_result_links,
        enabled,
        source,
        url_pattern,
        start_id,
        end_id,
        node,
        interval_ms,
        jitter_ms,
        retries,
        max_failures,
        output_dir,
        headers,
        cookies,
        proxy,
        timeout,
    ):
        report = {
            "enabled": bool(enabled),
            "source": source,
            "scheduled_count": 0,
            "success_count": 0,
            "failed_count": 0,
            "stopped_by_failure_guard": False,
            "output_dir": "",
            "items": [],
            "note": "自动下载未启用。",
        }
        if not enabled:
            return report

        targets = self._build_auto_download_targets(
            base_url=base_url,
            source=source,
            from_result_links=from_result_links,
            url_pattern=url_pattern,
            start_id=start_id,
            end_id=end_id,
            node=node,
        )
        if not targets:
            report["note"] = "未生成可下载目标。"
            return report

        if not output_dir:
            output_dir = CRAWLER_DOWNLOAD_DIR
        os.makedirs(output_dir, exist_ok=True)
        report["output_dir"] = output_dir
        report["scheduled_count"] = len(targets)
        report["note"] = "自动下载执行完成。"

        proxy_dict = None
        if proxy:
            proxy_url = proxy if proxy.startswith(("http://", "https://", "socks5://")) else f"http://{proxy}"
            proxy_dict = {"http": proxy_url, "https": proxy_url}

        session.headers.update(headers or {})
        if cookies:
            session.cookies.update(cookies)

        consecutive_failures = 0
        robots_cache = {}
        user_agent = (headers or {}).get("User-Agent", "*")
        for idx, target in enumerate(targets, start=1):
            if not self._is_running:
                report["note"] = "任务停止，自动下载中断。"
                break
            if not self._is_allowed_by_robots(target, user_agent, robots_cache):
                report["items"].append({
                    "ok": False,
                    "url": target,
                    "error": "blocked_by_robots",
                })
                report["failed_count"] += 1
                continue
            self.progress_update.emit(f"下载中({idx}/{len(targets)}): {target}")
            item = self._download_one(
                session=session,
                url=target,
                output_dir=output_dir,
                retries=retries,
                timeout=timeout,
                proxies=proxy_dict,
            )
            report["items"].append(item)
            if item.get("ok"):
                report["success_count"] += 1
                consecutive_failures = 0
            else:
                report["failed_count"] += 1
                consecutive_failures += 1
                if consecutive_failures >= max_failures:
                    report["stopped_by_failure_guard"] = True
                    report["note"] = "失败次数连续过多，已提前停止自动下载。"
                    break

            sleep_ms = interval_ms + random.randint(0, jitter_ms)
            time.sleep(max(0.2, sleep_ms / 1000.0))
        return report

    def _is_allowed_by_robots(self, target_url, user_agent, cache):
        try:
            parsed = urlparse(target_url)
            if not parsed.scheme or not parsed.netloc:
                return False
            key = f"{parsed.scheme}://{parsed.netloc}"
            parser = cache.get(key)
            if parser is None:
                parser = RobotFileParser()
                parser.set_url(urljoin(key, "/robots.txt"))
                parser.read()
                cache[key] = parser
            return parser.can_fetch(user_agent or "*", target_url)
        except Exception:
            return True

    def _build_auto_download_targets(
        self,
        base_url,
        source,
        from_result_links,
        url_pattern,
        start_id,
        end_id,
        node,
    ):
        targets = []
        if source == "result_links":
            seen = set()
            for item in from_result_links or []:
                url = str(item or "").strip()
                if not url or url in seen:
                    continue
                seen.add(url)
                targets.append(url)
            return targets

        if start_id > end_id:
            start_id, end_id = end_id, start_id
        end_id = min(end_id, start_id + 500)

        if url_pattern and "{id}" in url_pattern:
            for cur in range(start_id, end_id + 1):
                targets.append(url_pattern.replace("{id}", str(cur)))
            return targets

        base = (url_pattern or base_url or "").strip()
        if not base:
            return targets
        parsed = urlparse(base)
        query = parse_qs(parsed.query)
        for cur in range(start_id, end_id + 1):
            query_copy = dict(query)
            query_copy["id"] = [str(cur)]
            if node:
                query_copy["node"] = [str(node)]
            new_query = urlencode(query_copy, doseq=True)
            targets.append(urlunparse((parsed.scheme, parsed.netloc, parsed.path, parsed.params, new_query, parsed.fragment)))
        return targets

    @staticmethod
    def _safe_file_name(name):
        cleaned = re.sub(r'[\\/:*?"<>|]+', "_", str(name or "")).strip(" .")
        return cleaned or f"download_{uuid.uuid4().hex[:8]}"

    def _download_one(self, session, url, output_dir, retries, timeout, proxies):
        last_error = ""
        for attempt in range(retries + 1):
            try:
                with session.get(url, timeout=timeout, proxies=proxies, allow_redirects=True, stream=True) as resp:
                    if resp.status_code >= 400:
                        raise RuntimeError(f"HTTP {resp.status_code}")
                    file_name = ""
                    disposition = resp.headers.get("Content-Disposition", "")
                    match = re.search(r'filename\*?=(?:UTF-8\'\')?"?([^\";]+)"?', disposition, flags=re.I)
                    if match:
                        file_name = match.group(1).strip()
                    if not file_name:
                        path_name = os.path.basename(urlparse(resp.url).path or "")
                        file_name = path_name or ""
                    if not file_name:
                        ext = ".bin"
                        ct = (resp.headers.get("Content-Type") or "").lower()
                        if "zip" in ct:
                            ext = ".zip"
                        elif "pdf" in ct:
                            ext = ".pdf"
                        file_name = f"download_{uuid.uuid4().hex[:8]}{ext}"

                    file_name = self._safe_file_name(file_name)
                    file_path = os.path.join(output_dir, file_name)
                    if os.path.exists(file_path):
                        stem, ext = os.path.splitext(file_name)
                        file_path = os.path.join(output_dir, f"{stem}_{uuid.uuid4().hex[:6]}{ext}")

                    total = 0
                    with open(file_path, "wb") as f:
                        for chunk in resp.iter_content(chunk_size=1024 * 64):
                            if not self._is_running:
                                raise RuntimeError("任务已停止")
                            if not chunk:
                                continue
                            f.write(chunk)
                            total += len(chunk)
                    return {
                        "ok": True,
                        "url": url,
                        "saved_path": file_path,
                        "size_bytes": total,
                    }
            except Exception as e:
                last_error = str(e)
                if attempt < retries:
                    time.sleep(0.8 * (attempt + 1))
        return {
            "ok": False,
            "url": url,
            "error": last_error or "unknown",
        }

    def _export_nga_posts_to_markdown(
        self,
        session,
        source_url,
        enabled,
        target_uid,
        target_user_kw,
        page_start,
        page_end,
        collect_media,
        timeout,
        retries,
        proxies,
    ):
        report = {
            "enabled": bool(enabled),
            "ok": False,
            "thread_id": "",
            "title": "",
            "scanned_pages": 0,
            "matched_floors": 0,
            "matched_users": [],
            "media_count": 0,
            "output_markdown": "",
            "error": "",
        }
        if not enabled:
            report["error"] = "NGA 导出未启用。"
            return report

        tid = self._extract_nga_tid(source_url)
        if not tid:
            report["error"] = "当前 URL 不是 NGA 帖子页或缺少 tid。"
            return report
        report["thread_id"] = tid

        try:
            os.makedirs(CRAWLER_NGA_EXPORT_DIR, exist_ok=True)
            floor_rows, title, matched_users, max_page, media_items = self._crawl_nga_pages(
                session=session,
                tid=tid,
                target_uid=target_uid,
                target_user_kw=target_user_kw,
                page_start=page_start,
                page_end=page_end,
                collect_media=collect_media,
                timeout=timeout,
                retries=retries,
                proxies=proxies,
            )
            report["title"] = title
            report["scanned_pages"] = max(0, max_page - page_start + 1) if page_end <= 0 else max(0, page_end - page_start + 1)
            report["matched_floors"] = len(floor_rows)
            report["matched_users"] = sorted(matched_users)
            report["media_count"] = len(media_items)

            md_name = f"nga_{tid}_{datetime.datetime.now().strftime('%Y%m%d_%H%M%S')}.md"
            md_path = os.path.join(CRAWLER_NGA_EXPORT_DIR, md_name)
            md_text = self._build_nga_markdown(
                tid=tid,
                title=title,
                source_url=source_url,
                floor_rows=floor_rows,
                media_items=media_items,
            )
            with open(md_path, "w", encoding="utf-8") as f:
                f.write(md_text)
            report["output_markdown"] = md_path
            report["ok"] = True
            report["error"] = ""
        except Exception as e:
            report["error"] = str(e)
        return report

    @staticmethod
    def _extract_nga_tid(url):
        try:
            parsed = urlparse(url or "")
            if "nga.cn" not in (parsed.netloc or ""):
                return ""
            q = parse_qs(parsed.query)
            tid = (q.get("tid") or [""])[0]
            if str(tid).isdigit():
                return str(tid)
        except Exception:
            return ""
        return ""

    def _crawl_nga_pages(
        self,
        session,
        tid,
        target_uid,
        target_user_kw,
        page_start,
        page_end,
        collect_media,
        timeout,
        retries,
        proxies,
    ):
        floor_rows = []
        media_items = []
        matched_users = set()
        max_page = page_start
        title = ""
        page = page_start
        while self._is_running:
            if page_end > 0 and page > page_end:
                break
            self.progress_update.emit(f"NGA 导出: 扫描第 {page} 页")
            payload = self._fetch_nga_lite_page(
                session=session,
                tid=tid,
                page=page,
                timeout=timeout,
                retries=retries,
                proxies=proxies,
            )
            if not payload:
                break
            users, replies, t_title, discovered_max_page = payload
            if t_title:
                title = t_title
            max_page = max(max_page, discovered_max_page, page)

            for reply in replies.values():
                floor_no = self._to_int(reply.get("lou"), default=-1)
                if floor_no < 0:
                    continue
                content = reply.get("content")
                if not content:
                    continue
                author_uid = str(reply.get("authorid", "")).strip()
                author_name = ""
                user_info = users.get(author_uid) or users.get(self._to_int(author_uid, default=-1)) or {}
                if isinstance(user_info, dict):
                    author_name = str(user_info.get("username", "")).strip()

                if not self._match_nga_target(author_uid, author_name, target_uid, target_user_kw):
                    continue
                matched_users.add(author_name or author_uid or "unknown")

                normalized, floor_media = self._format_nga_content(content, collect_media=collect_media)
                post_time = str(reply.get("postdate", "")).strip()
                post_pid = str(reply.get("pid", "")).strip()
                floor_rows.append({
                    "floor": floor_no,
                    "pid": post_pid,
                    "uid": author_uid,
                    "username": author_name,
                    "post_time": post_time,
                    "content": normalized,
                })
                if collect_media and floor_media:
                    media_items.extend(floor_media)

            if page >= max_page:
                break
            page += 1

        floor_rows.sort(key=lambda x: x.get("floor", -1))
        return floor_rows, title, matched_users, max_page, self._uniq_media(media_items)

    def _fetch_nga_lite_page(self, session, tid, page, timeout, retries, proxies):
        last_error = None
        params = {"tid": tid, "page": page, "lite": "js"}
        for attempt in range(retries + 1):
            try:
                resp = session.get(
                    "https://bbs.nga.cn/read.php",
                    params=params,
                    timeout=timeout,
                    proxies=proxies,
                    allow_redirects=True,
                )
                resp.encoding = "gbk"
                text = (resp.text or "").replace("  ", "")
                if "服务器忙" in text:
                    raise RuntimeError("服务器忙")
                p1 = text.find('"__U":')
                p2 = text.find(',"__R":')
                p3 = text.find(',"__T":')
                if min(p1, p2, p3) < 0:
                    raise RuntimeError("NGA 数据结构解析失败")
                user_text = text[p1 + 6:p2]
                reply_text = text[p2 + 7:p3]
                post_misc = text[p3:]
                users = json.loads(user_text, strict=False) if user_text else {}
                replies = json.loads(reply_text, strict=False) if reply_text else {}
                title = ""
                s1 = post_misc.find('"subject":"')
                s2 = post_misc.find('","locked":')
                if s1 >= 0 and s2 > s1:
                    title = post_misc[s1 + 11:s2]
                    title = html_lib.unescape(title).strip()
                rows = 0
                r1 = post_misc.find(',"__ROWS":')
                r2 = post_misc.find(',"__PAGE"')
                if r1 >= 0 and r2 > r1:
                    rows_str = post_misc[r1 + 10:r2]
                    rows = self._to_int(rows_str, default=0)
                max_page = max(1, int(rows / 20) + 1)
                return users if isinstance(users, dict) else {}, replies if isinstance(replies, dict) else {}, title, max_page
            except Exception as e:
                last_error = e
                if attempt < retries:
                    time.sleep(0.8 * (attempt + 1))
                    continue
                raise RuntimeError(f"NGA 第{page}页拉取失败: {last_error}")
        return None

    @staticmethod
    def _to_int(value, default=0):
        try:
            return int(str(value).strip())
        except Exception:
            return default

    @staticmethod
    def _match_nga_target(author_uid, author_name, target_uid, target_user_kw):
        uid_ok = True
        if target_uid:
            uid_ok = str(author_uid or "") == str(target_uid)
        name_ok = True
        if target_user_kw:
            name_ok = target_user_kw.lower() in str(author_name or "").lower()
        return uid_ok and name_ok

    def _format_nga_content(self, raw, collect_media=True):
        text = str(raw or "")
        media = []

        text = text.replace("&lt;br/&gt;", "\n").replace("&lt;br&gt;", "\n")
        text = text.replace("<br/>", "\n").replace("<br>", "\n")
        text = html_lib.unescape(text)

        def repl_img(m):
            url = (m.group(1) or "").strip()
            if url.startswith("./"):
                url = "https://img.nga.178.com/attachments/" + url[2:]
            if collect_media and url:
                media.append({"type": "image", "url": url})
            return f"![img]({url})" if url else ""

        def repl_video(m):
            url = (m.group(1) or "").strip()
            if url.startswith("./"):
                url = "https://img.nga.178.com/attachments/" + url[2:]
            if collect_media and url:
                media.append({"type": "video", "url": url})
            return f"[video]({url})" if url else ""

        def repl_audio(m):
            url = (m.group(1) or "").strip()
            if url.startswith("./"):
                url = "https://img.nga.178.com/attachments/" + url[2:]
            if collect_media and url:
                media.append({"type": "audio", "url": url})
            return f"[audio]({url})" if url else ""

        text = re.sub(r"\[img\](.+?)\[/img\]", repl_img, text, flags=re.I | re.S)
        text = re.sub(r"\[flash=video\](.+?)\[/flash\]", repl_video, text, flags=re.I | re.S)
        text = re.sub(r"\[audio\](.+?)\[/audio\]", repl_audio, text, flags=re.I | re.S)
        text = re.sub(r"\[flash=audio\](.+?)\[/flash\]", repl_audio, text, flags=re.I | re.S)

        text = re.sub(r"\[url=(.+?)\](.+?)\[/url\]", r"[\2](\1)", text, flags=re.I | re.S)
        text = re.sub(r"\[url\](.+?)\[/url\]", r"[\1](\1)", text, flags=re.I | re.S)
        text = re.sub(r"\[/?b\]", "**", text, flags=re.I)
        text = re.sub(r"\[/?i\]", "*", text, flags=re.I)
        text = re.sub(r"\[del\](.+?)\[/del\]", r"~~\1~~", text, flags=re.I | re.S)
        text = re.sub(r"\[(table|tr|td)\d*\]", r"<\1>", text, flags=re.I)
        text = re.sub(r"\[/((table|tr|td)\d*)\]", lambda m: f"</{re.sub(r'\\d+', '', m.group(1))}>", text, flags=re.I)

        def repl_collapse(m):
            summary = (m.group(1) or "").strip()
            body = (m.group(2) or "").strip()
            title = summary[1:] if summary.startswith("=") else "已折叠，点击展开"
            return f"\n<details><summary>{title}</summary>\n\n{body}\n\n</details>\n"

        text = re.sub(r"\[collapse(=[^\]]+)?\](.+?)\[/collapse\]", repl_collapse, text, flags=re.I | re.S)
        text = re.sub(r"\[/?(quote|size=[^\]]+|color=[^\]]+|u|align=[^\]]+|l|r)\]", "", text, flags=re.I)
        text = re.sub(r"\[/?(size|color|align)\]", "", text, flags=re.I)
        text = re.sub(r"\n{3,}", "\n\n", text).strip()
        return text, media

    @staticmethod
    def _uniq_media(media_items):
        uniq = []
        seen = set()
        for item in media_items or []:
            url = str((item or {}).get("url", "")).strip()
            tp = str((item or {}).get("type", "")).strip()
            if not url:
                continue
            key = f"{tp}:{url}"
            if key in seen:
                continue
            seen.add(key)
            uniq.append({"type": tp or "media", "url": url})
        return uniq

    def _build_nga_markdown(self, tid, title, source_url, floor_rows, media_items):
        lines = []
        top_title = title or f"NGA 帖子 {tid}"
        lines.append(f"# {top_title}")
        lines.append("")
        lines.append(f"- 帖子ID: `{tid}`")
        lines.append(f"- 来源: {source_url}")
        lines.append(f"- 导出时间: {datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
        lines.append(f"- 匹配楼层数: `{len(floor_rows)}`")
        lines.append("")

        if media_items:
            lines.append("## 媒体索引")
            lines.append("")
            for idx, media in enumerate(media_items, start=1):
                media_url = media.get("url", "")
                media_type = media.get("type", "media")
                media_id = hashlib.md5(media_url.encode("utf-8")).hexdigest()[:10]
                lines.append(f"{idx}. `{media_type}` [{media_id}]({media_url})")
            lines.append("")

        lines.append("## 楼层内容")
        lines.append("")
        if not floor_rows:
            lines.append("> 无匹配楼层。")
            lines.append("")
            return "\n".join(lines)

        for row in floor_rows:
            floor = row.get("floor", "")
            pid = row.get("pid", "")
            uname = row.get("username", "") or "未知用户"
            uid = row.get("uid", "")
            ptime = row.get("post_time", "")
            lines.append(f"### {floor} 楼  `{uname}` (uid:{uid})  <pid:{pid}>")
            lines.append("")
            if ptime:
                lines.append(f"> 发布时间: {ptime}")
                lines.append("")
            content = row.get("content", "") or ""
            lines.append(content)
            lines.append("")
            lines.append("---")
            lines.append("")
        return "\n".join(lines)

    @staticmethod
    def _try_parse_json(body_text):
        if not body_text:
            return None
        text = body_text.strip()
        if not text:
            return None
        if text.startswith("{") or text.startswith("["):
            try:
                return json.loads(text)
            except Exception:
                return None
        return None

    def stop_task(self):
        self._is_running = False


class WebCrawlerWidget(QWidget):
    feature_name = "网页爬虫"
    trigger_crawl = pyqtSignal(dict)
    trigger_stop = pyqtSignal()

    def __init__(self):
        super().__init__()
        os.makedirs(CRAWLER_DATA_DIR, exist_ok=True)
        os.makedirs(CRAWLER_HISTORY_DIR, exist_ok=True)
        self._templates = {}
        self._crawl_results = []
        self._last_result_snapshot = None
        self._setup_ui()
        self._load_templates()
        self._setup_worker_thread()

    def hideEvent(self, event):
        super().hideEvent(event)
        if hasattr(self, "worker"):
            self.trigger_stop.emit()

    def _setup_worker_thread(self):
        self.worker = CrawlerWorker()
        self.thread = QThread()
        self.worker.moveToThread(self.thread)

        self.worker.progress_update.connect(self._update_status)
        self.worker.result_ready.connect(self._show_result)
        self.worker.finished.connect(self._on_crawl_finished)

        self.trigger_crawl.connect(self.worker.start_new_task)
        self.trigger_stop.connect(self.worker.stop_task)

        self.thread.finished.connect(self.thread.deleteLater)
        self.destroyed.connect(self.thread.quit)
        self.thread.start()

    def _setup_ui(self):
        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(24, 24, 24, 24)
        main_layout.setSpacing(16)

        header_frame = QFrame()
        header_frame.setStyleSheet("""
            QFrame {
                background-color: white;
                border: 1px solid #EAEAEA;
                border-radius: 10px;
            }
            QLabel {
                border: none;
            }
        """)
        header_layout = QVBoxLayout(header_frame)
        title_label = QLabel(self.feature_name)
        title_label.setStyleSheet("font-size: 20px; font-weight: bold; color: #333;")
        desc_label = QLabel("支持静态与动态抓取、正文提取与自动下载队列（限速/重试/熔断）。")
        desc_label.setStyleSheet("font-size: 13px; color: #666;")
        header_layout.addWidget(title_label)
        header_layout.addWidget(desc_label)
        main_layout.addWidget(header_frame)

        config_frame = QFrame()
        config_frame.setStyleSheet("""
            QFrame {
                background-color: white;
                border: 1px solid #EAEAEA;
                border-radius: 10px;
            }
            QLabel {
                font-weight: bold;
                border: none;
                color: #444;
            }
            QLineEdit, QTextEdit, QSpinBox, QComboBox {
                border: 1px solid #ddd;
                border-radius: 6px;
                background-color: #fafafa;
                padding: 6px 8px;
            }
            QLineEdit:focus, QTextEdit:focus, QSpinBox:focus, QComboBox:focus {
                border: 1px solid #2196F3;
                background-color: #fff;
            }
        """)
        config_layout = QVBoxLayout(config_frame)
        config_layout.setContentsMargins(16, 16, 16, 16)
        config_layout.setSpacing(10)

        self.config_tabs = QTabWidget()
        config_layout.addWidget(self.config_tabs)

        def _build_tab():
            tab = QWidget()
            tab_layout = QVBoxLayout(tab)
            tab_layout.setContentsMargins(10, 10, 10, 10)
            tab_layout.setSpacing(10)
            return tab, tab_layout

        general_tab, general_layout = _build_tab()
        request_tab, request_layout = _build_tab()
        extract_tab, extract_layout = _build_tab()
        download_tab, download_layout = _build_tab()
        nga_tab, nga_layout = _build_tab()

        self._tab_idx_general = self.config_tabs.addTab(general_tab, "常规")
        self._tab_idx_request = self.config_tabs.addTab(request_tab, "请求详情")
        self._tab_idx_extract = self.config_tabs.addTab(extract_tab, "内容提取")
        self._tab_idx_download = self.config_tabs.addTab(download_tab, "自动下载")
        self._tab_idx_nga = self.config_tabs.addTab(nga_tab, "NGA 导出")

        row1 = QHBoxLayout()
        row1.addWidget(QLabel("目标网址:"))
        self.url_edit = QLineEdit()
        self.url_edit.setPlaceholderText("https://example.com")
        row1.addWidget(self.url_edit, 1)
        row1_widget = QWidget()
        row1_widget.setLayout(row1)
        general_layout.addWidget(row1_widget)

        row_template = QHBoxLayout()
        row_template.addWidget(QLabel("任务模板:"))
        self.template_combo = QComboBox()
        self.template_combo.setEditable(True)
        self.template_combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.template_combo.setPlaceholderText("输入模板名后可保存，或选择模板一键复用")
        self.template_combo.activated.connect(lambda _i: self._apply_template())
        row_template.addWidget(self.template_combo, 1)
        self.save_template_btn = QPushButton("保存模板")
        self.save_template_btn.clicked.connect(self._save_template)
        row_template.addWidget(self.save_template_btn)
        self.apply_template_btn = QPushButton("应用模板")
        self.apply_template_btn.clicked.connect(self._apply_template)
        row_template.addWidget(self.apply_template_btn)
        self.delete_template_btn = QPushButton("删除模板")
        self.delete_template_btn.clicked.connect(self._delete_template)
        row_template.addWidget(self.delete_template_btn)
        row_template_widget = QWidget()
        row_template_widget.setLayout(row_template)
        general_layout.addWidget(row_template_widget)

        row_mode = QHBoxLayout()
        row_mode.addWidget(QLabel("功能模式:"))
        self.feature_mode_combo = QComboBox()
        self.feature_mode_combo.addItem("网页信息爬取", FEATURE_MODE_WEB)
        self.feature_mode_combo.addItem("自动下载", FEATURE_MODE_DOWNLOAD)
        self.feature_mode_combo.addItem("NGA 爬取导出", FEATURE_MODE_NGA)
        self.feature_mode_combo.currentIndexChanged.connect(self._on_feature_mode_changed)
        row_mode.addWidget(self.feature_mode_combo)
        row_mode.addStretch()
        row_mode_widget = QWidget()
        row_mode_widget.setLayout(row_mode)
        general_layout.addWidget(row_mode_widget)

        row2 = QHBoxLayout()
        row2.addWidget(QLabel("抓取模式:"))
        self.mode_combo = QComboBox()
        self.mode_combo.addItem("静态抓取（requests）", MODE_STATIC)
        self.mode_combo.addItem("动态抓取（Playwright/Selenium）", MODE_DYNAMIC)
        self.mode_combo.currentIndexChanged.connect(self._on_mode_changed)
        row2.addWidget(self.mode_combo)

        row2.addSpacing(14)
        row2.addWidget(QLabel("请求方法:"))
        self.method_combo = QComboBox()
        self.method_combo.addItem("GET", METHOD_GET)
        self.method_combo.addItem("POST", METHOD_POST)
        self.method_combo.currentIndexChanged.connect(self._on_mode_changed)
        row2.addWidget(self.method_combo)

        row2.addSpacing(20)
        row2.addWidget(QLabel("超时(秒):"))
        self.timeout_spin = QSpinBox()
        self.timeout_spin.setRange(3, 120)
        self.timeout_spin.setValue(15)
        row2.addWidget(self.timeout_spin)

        row2.addSpacing(14)
        row2.addWidget(QLabel("重试次数:"))
        self.retry_spin = QSpinBox()
        self.retry_spin.setRange(0, 5)
        self.retry_spin.setValue(1)
        row2.addWidget(self.retry_spin)

        row2.addSpacing(20)
        self.wait_label = QLabel("动态等待(ms):")
        row2.addWidget(self.wait_label)
        self.dynamic_wait_spin = QSpinBox()
        self.dynamic_wait_spin.setRange(500, 30000)
        self.dynamic_wait_spin.setValue(2500)
        row2.addWidget(self.dynamic_wait_spin)

        row2.addSpacing(14)
        row2.addWidget(QLabel("爬取深度:"))
        self.crawl_depth_spin = QSpinBox()
        self.crawl_depth_spin.setRange(0, 10)
        self.crawl_depth_spin.setValue(0)
        row2.addWidget(self.crawl_depth_spin)

        row2.addSpacing(14)
        row2.addWidget(QLabel("链接跟随规则:"))
        self.follow_pattern_edit = QLineEdit()
        self.follow_pattern_edit.setPlaceholderText("正则表达式，留空表示不限制")
        row2.addWidget(self.follow_pattern_edit, 1)
        row2.addStretch()
        row2_widget = QWidget()
        row2_widget.setLayout(row2)
        general_layout.addWidget(row2_widget)

        row3 = QHBoxLayout()
        row3.addWidget(QLabel("代理服务器:"))
        self.proxy_edit = QLineEdit()
        self.proxy_edit.setPlaceholderText("127.0.0.1:7890 或 http://127.0.0.1:7890")
        row3.addWidget(self.proxy_edit, 1)
        row3_widget = QWidget()
        row3_widget.setLayout(row3)
        general_layout.addWidget(row3_widget)

        row4 = QHBoxLayout()
        row4.addWidget(QLabel("Cookie:"))
        self.cookie_edit = QLineEdit()
        self.cookie_edit.setPlaceholderText("k1=v1; k2=v2")
        row4.addWidget(self.cookie_edit, 1)
        row4_widget = QWidget()
        row4_widget.setLayout(row4)
        request_layout.addWidget(row4_widget)

        row5 = QHBoxLayout()
        row5.addWidget(QLabel("Headers:"))
        self.header_edit = QTextEdit()
        self.header_edit.setPlaceholderText(
            "支持两种格式：\n"
            "1) JSON: {\"User-Agent\": \"...\"}\n"
            "2) 每行 Key: Value"
        )
        self.header_edit.setFixedHeight(90)
        row5.addWidget(self.header_edit, 1)
        row5_widget = QWidget()
        row5_widget.setLayout(row5)
        request_layout.addWidget(row5_widget)

        row6 = QHBoxLayout()
        self.include_links_chk = QCheckBox("结果中包含链接列表")
        self.include_links_chk.setChecked(True)
        row6.addWidget(self.include_links_chk)
        row6.addStretch()
        row6_widget = QWidget()
        row6_widget.setLayout(row6)
        extract_layout.addWidget(row6_widget)

        row7 = QHBoxLayout()
        row7.addWidget(QLabel("POST 请求体:"))
        self.request_body_edit = QTextEdit()
        self.request_body_edit.setPlaceholderText(
            "仅 POST 模式生效。\n可输入 JSON 或纯文本。"
        )
        self.request_body_edit.setFixedHeight(80)
        row7.addWidget(self.request_body_edit, 1)
        row7_widget = QWidget()
        row7_widget.setLayout(row7)
        request_layout.addWidget(row7_widget)

        row8 = QHBoxLayout()
        row8.addWidget(QLabel("选择器抽取规则:"))
        self.selector_edit = QTextEdit()
        self.selector_edit.setPlaceholderText(
            "每行一条规则：字段名 = CSS选择器 | 提取方式\n"
            "提取方式: text(默认) / html / attr:属性名\n"
            "示例:\n"
            "title = h1\n"
            "first_link = a.result-link | attr:href"
        )
        self.selector_edit.setFixedHeight(100)
        row8.addWidget(self.selector_edit, 1)
        row8_widget = QWidget()
        row8_widget.setLayout(row8)
        extract_layout.addWidget(row8_widget)

        row9 = QHBoxLayout()
        row9.addWidget(QLabel("删除标签(CSS):"))
        self.remove_selectors_edit = QLineEdit()
        self.remove_selectors_edit.setPlaceholderText(".ads, .popup, script, style")
        row9.addWidget(self.remove_selectors_edit, 1)
        row9_widget = QWidget()
        row9_widget.setLayout(row9)
        extract_layout.addWidget(row9_widget)

        row10 = QHBoxLayout()
        row10.addWidget(QLabel("保留标签(可选):"))
        self.keep_tags_edit = QLineEdit()
        self.keep_tags_edit.setPlaceholderText("article,p,h1,h2,h3,a,li")
        row10.addWidget(self.keep_tags_edit, 1)
        self.extract_download_links_chk = QCheckBox("抓取下载地址")
        self.extract_download_links_chk.setChecked(True)
        row10.addWidget(self.extract_download_links_chk)
        row10.addWidget(QLabel("下载扩展名:"))
        self.download_exts_edit = QLineEdit()
        self.download_exts_edit.setPlaceholderText("zip,rar,7z,pdf,mp3,flac,wav,mp4,mkv,exe")
        row10.addWidget(self.download_exts_edit, 1)
        row10_widget = QWidget()
        row10_widget.setLayout(row10)
        extract_layout.addWidget(row10_widget)

        row11 = QHBoxLayout()
        row11.addWidget(QLabel("正文提取引擎:"))
        self.extract_engine_combo = QComboBox()
        self.extract_engine_combo.addItem("自动（trafilatura > readability > bs4）", "auto")
        self.extract_engine_combo.addItem("trafilatura（优先正文）", "trafilatura")
        self.extract_engine_combo.addItem("readability（新闻页）", "readability")
        self.extract_engine_combo.addItem("bs4 基础提取", "bs4")
        row11.addWidget(self.extract_engine_combo)
        row11.addStretch()
        row11_widget = QWidget()
        row11_widget.setLayout(row11)
        extract_layout.addWidget(row11_widget)

        row12 = QHBoxLayout()
        self.auto_download_chk = QCheckBox("启用自动下载队列（合规限速）")
        self.auto_download_chk.setChecked(False)
        self.auto_download_chk.toggled.connect(self._on_auto_download_toggled)
        row12.addWidget(self.auto_download_chk)
        row12.addWidget(QLabel("来源:"))
        self.auto_download_source_combo = QComboBox()
        self.auto_download_source_combo.addItem("结果中的下载链接", "result_links")
        self.auto_download_source_combo.addItem("URL模板({id})/按id连续", "url_pattern")
        row12.addWidget(self.auto_download_source_combo)
        row12.addStretch()
        row12_widget = QWidget()
        row12_widget.setLayout(row12)
        download_layout.addWidget(row12_widget)

        row13 = QHBoxLayout()
        row13.addWidget(QLabel("下载URL模板:"))
        self.auto_download_pattern_edit = QLineEdit()
        self.auto_download_pattern_edit.setPlaceholderText("https://dl.wenku8.com/down.php?type=utf8&node=2&id={id}")
        row13.addWidget(self.auto_download_pattern_edit, 1)
        row13_widget = QWidget()
        row13_widget.setLayout(row13)
        download_layout.addWidget(row13_widget)

        row14 = QHBoxLayout()
        row14.addWidget(QLabel("起始ID:"))
        self.auto_download_start_spin = QSpinBox()
        self.auto_download_start_spin.setRange(1, 99999999)
        self.auto_download_start_spin.setValue(1)
        row14.addWidget(self.auto_download_start_spin)
        row14.addWidget(QLabel("结束ID:"))
        self.auto_download_end_spin = QSpinBox()
        self.auto_download_end_spin.setRange(1, 99999999)
        self.auto_download_end_spin.setValue(1)
        row14.addWidget(self.auto_download_end_spin)
        row14.addWidget(QLabel("node(可选):"))
        self.auto_download_node_edit = QLineEdit()
        self.auto_download_node_edit.setPlaceholderText("例如 2")
        self.auto_download_node_edit.setFixedWidth(90)
        row14.addWidget(self.auto_download_node_edit)
        row14.addWidget(QLabel("间隔ms:"))
        self.auto_download_interval_spin = QSpinBox()
        self.auto_download_interval_spin.setRange(500, 60000)
        self.auto_download_interval_spin.setValue(2200)
        row14.addWidget(self.auto_download_interval_spin)
        row14.addWidget(QLabel("随机抖动ms:"))
        self.auto_download_jitter_spin = QSpinBox()
        self.auto_download_jitter_spin.setRange(0, 15000)
        self.auto_download_jitter_spin.setValue(800)
        row14.addWidget(self.auto_download_jitter_spin)
        row14.addStretch()
        row14_widget = QWidget()
        row14_widget.setLayout(row14)
        download_layout.addWidget(row14_widget)

        row15 = QHBoxLayout()
        row15.addWidget(QLabel("下载重试:"))
        self.auto_download_retry_spin = QSpinBox()
        self.auto_download_retry_spin.setRange(0, 5)
        self.auto_download_retry_spin.setValue(2)
        row15.addWidget(self.auto_download_retry_spin)
        row15.addWidget(QLabel("连续失败熔断:"))
        self.auto_download_fail_guard_spin = QSpinBox()
        self.auto_download_fail_guard_spin.setRange(1, 20)
        self.auto_download_fail_guard_spin.setValue(5)
        row15.addWidget(self.auto_download_fail_guard_spin)
        row15.addWidget(QLabel("下载目录:"))
        self.auto_download_dir_edit = QLineEdit()
        self.auto_download_dir_edit.setPlaceholderText(CRAWLER_DOWNLOAD_DIR)
        row15.addWidget(self.auto_download_dir_edit, 1)
        row15_widget = QWidget()
        row15_widget.setLayout(row15)
        download_layout.addWidget(row15_widget)

        row16 = QHBoxLayout()
        self.nga_export_chk = QCheckBox("启用 NGA 逐页楼层导出(MD)")
        self.nga_export_chk.setChecked(False)
        self.nga_export_chk.toggled.connect(self._on_nga_export_toggled)
        row16.addWidget(self.nga_export_chk)
        row16.addWidget(QLabel("目标UID:"))
        self.nga_uid_edit = QLineEdit()
        self.nga_uid_edit.setPlaceholderText("可选，例如 61966329")
        self.nga_uid_edit.setFixedWidth(150)
        row16.addWidget(self.nga_uid_edit)
        row16.addWidget(QLabel("用户名关键词:"))
        self.nga_user_kw_edit = QLineEdit()
        self.nga_user_kw_edit.setPlaceholderText("可选，模糊匹配用户名")
        row16.addWidget(self.nga_user_kw_edit, 1)
        row16.addStretch()
        row16_widget = QWidget()
        row16_widget.setLayout(row16)
        nga_layout.addWidget(row16_widget)

        row17 = QHBoxLayout()
        row17.addWidget(QLabel("起始页:"))
        self.nga_page_start_spin = QSpinBox()
        self.nga_page_start_spin.setRange(1, 99999)
        self.nga_page_start_spin.setValue(1)
        row17.addWidget(self.nga_page_start_spin)
        row17.addWidget(QLabel("结束页(0=自动到末页):"))
        self.nga_page_end_spin = QSpinBox()
        self.nga_page_end_spin.setRange(0, 99999)
        self.nga_page_end_spin.setValue(0)
        row17.addWidget(self.nga_page_end_spin)
        self.nga_collect_media_chk = QCheckBox("媒体链接索引(图片/音频/视频)")
        self.nga_collect_media_chk.setChecked(True)
        row17.addWidget(self.nga_collect_media_chk)
        row17.addStretch()
        row17_widget = QWidget()
        row17_widget.setLayout(row17)
        nga_layout.addWidget(row17_widget)

        general_layout.addStretch()
        request_layout.addStretch()
        extract_layout.addStretch()
        download_layout.addStretch()
        nga_layout.addStretch()

        main_layout.addWidget(config_frame)

        action_layout = QHBoxLayout()
        self.start_btn = QPushButton("开始抓取")
        self.start_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.start_btn.clicked.connect(self._start_crawl)
        action_layout.addWidget(self.start_btn)

        self.stop_btn = QPushButton("停止")
        self.stop_btn.setEnabled(False)
        self.stop_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.stop_btn.clicked.connect(self._stop_crawl)
        action_layout.addWidget(self.stop_btn)

        self.load_last_btn = QPushButton("载入最近结果")
        self.load_last_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.load_last_btn.clicked.connect(self._load_latest_history)
        action_layout.addWidget(self.load_last_btn)

        self.open_history_btn = QPushButton("打开历史目录")
        self.open_history_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.open_history_btn.clicked.connect(self._open_history_dir)
        action_layout.addWidget(self.open_history_btn)

        action_layout.addStretch()
        main_layout.addLayout(action_layout)

        self.result_stack = QStackedWidget()

        self.result_json_tree = QTreeWidget()
        self.result_json_tree.setColumnCount(2)
        self.result_json_tree.setHeaderLabels(["字段", "值"])
        self.result_json_tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.result_json_tree.header().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.result_stack.addWidget(self.result_json_tree)

        self.download_report_table = QTableWidget()
        self.download_report_table.setColumnCount(5)
        self.download_report_table.setHorizontalHeaderLabels(["URL", "状态", "文件路径", "大小(Bytes)", "错误信息"])
        self.download_report_table.setAlternatingRowColors(True)
        self.download_report_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.download_report_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.download_report_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.download_report_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.download_report_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.download_report_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self.download_report_table.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        self.result_stack.addWidget(self.download_report_table)

        self.nga_preview_browser = QTextBrowser()
        self.nga_preview_browser.setOpenExternalLinks(True)
        self.nga_preview_browser.setPlaceholderText("NGA 导出预览将在这里显示...")
        self.result_stack.addWidget(self.nga_preview_browser)

        main_layout.addWidget(self.result_stack, 1)

        self.status_label = QLabel("就绪")
        self.status_label.setStyleSheet("color: #777; margin-left: 4px;")
        main_layout.addWidget(self.status_label)

        self._on_auto_download_toggled(False)
        self._on_nga_export_toggled(False)
        self._on_feature_mode_changed(0)
        self._on_mode_changed(0)

    def _on_mode_changed(self, _index):
        is_dynamic = self.mode_combo.currentData() == MODE_DYNAMIC
        self.wait_label.setVisible(is_dynamic)
        self.dynamic_wait_spin.setVisible(is_dynamic)
        is_post = self.method_combo.currentData() == METHOD_POST
        self.request_body_edit.setVisible(is_post)

    def _on_auto_download_toggled(self, checked):
        widgets = [
            self.auto_download_source_combo,
            self.auto_download_pattern_edit,
            self.auto_download_start_spin,
            self.auto_download_end_spin,
            self.auto_download_node_edit,
            self.auto_download_interval_spin,
            self.auto_download_jitter_spin,
            self.auto_download_retry_spin,
            self.auto_download_fail_guard_spin,
            self.auto_download_dir_edit,
        ]
        for w in widgets:
            w.setEnabled(bool(checked))

    def _on_nga_export_toggled(self, checked):
        widgets = [
            self.nga_uid_edit,
            self.nga_user_kw_edit,
            self.nga_page_start_spin,
            self.nga_page_end_spin,
            self.nga_collect_media_chk,
        ]
        for w in widgets:
            w.setEnabled(bool(checked))

    def _on_feature_mode_changed(self, _index):
        mode = self.feature_mode_combo.currentData() if hasattr(self, "feature_mode_combo") else FEATURE_MODE_WEB
        show_web = mode == FEATURE_MODE_WEB
        show_download = mode == FEATURE_MODE_DOWNLOAD
        show_nga = mode == FEATURE_MODE_NGA
        if hasattr(self, "config_tabs"):
            extract_idx = getattr(self, "_tab_idx_extract", None)
            download_idx = getattr(self, "_tab_idx_download", None)
            nga_idx = getattr(self, "_tab_idx_nga", None)
            general_idx = getattr(self, "_tab_idx_general", 0)

            if isinstance(extract_idx, int):
                self.config_tabs.setTabEnabled(extract_idx, show_web)
            if isinstance(download_idx, int):
                self.config_tabs.setTabEnabled(download_idx, show_download)
            if isinstance(nga_idx, int):
                self.config_tabs.setTabEnabled(nga_idx, show_nga)

            current_idx = self.config_tabs.currentIndex()
            if current_idx >= 0 and not self.config_tabs.isTabEnabled(current_idx):
                self.config_tabs.setCurrentIndex(general_idx)

    def _parse_headers(self):
        raw_text = self.header_edit.toPlainText().strip()
        if not raw_text:
            return {}

        try:
            if raw_text.startswith("{"):
                parsed = json.loads(raw_text)
                if isinstance(parsed, dict):
                    return {str(k): str(v) for k, v in parsed.items()}
        except Exception:
            pass

        headers = {}
        for line in raw_text.splitlines():
            line = line.strip()
            if not line:
                continue
            if ":" not in line:
                continue
            k, v = line.split(":", 1)
            k = k.strip()
            v = v.strip()
            if k:
                headers[k] = v
        return headers

    def _parse_cookies(self):
        cookie_text = self.cookie_edit.text().strip()
        if not cookie_text:
            return {}

        cookies = {}
        for pair in re.split(r"[;\n]+", cookie_text):
            pair = pair.strip()
            if not pair or "=" not in pair:
                continue
            k, v = pair.split("=", 1)
            k = k.strip()
            v = v.strip()
            if k:
                cookies[k] = v
        return cookies

    def _start_crawl(self):
        url = self.url_edit.text().strip()
        if not url:
            QMessageBox.warning(self, "提示", "请输入目标网址。")
            return
        feature_mode = self.feature_mode_combo.currentData() if hasattr(self, "feature_mode_combo") else FEATURE_MODE_WEB

        config = {
            "feature_mode": feature_mode,
            "url": url,
            "mode": self.mode_combo.currentData(),
            "method": self.method_combo.currentData(),
            "timeout": self.timeout_spin.value(),
            "retries": self.retry_spin.value(),
            "dynamic_wait_ms": self.dynamic_wait_spin.value(),
            "crawl_depth": self.crawl_depth_spin.value(),
            "follow_pattern": self.follow_pattern_edit.text().strip(),
            "proxy": self.proxy_edit.text().strip(),
            "headers": self._parse_headers(),
            "cookies": self._parse_cookies(),
            "request_body": self.request_body_edit.toPlainText() if feature_mode == FEATURE_MODE_WEB else "",
            "selectors": self._parse_selectors() if feature_mode == FEATURE_MODE_WEB else [],
            "include_links": self.include_links_chk.isChecked() if feature_mode == FEATURE_MODE_WEB else False,
            "remove_selectors": self._parse_csv_items(self.remove_selectors_edit.text()) if feature_mode == FEATURE_MODE_WEB else [],
            "keep_tags": self._parse_csv_items(self.keep_tags_edit.text()) if feature_mode == FEATURE_MODE_WEB else [],
            "extract_download_links": self.extract_download_links_chk.isChecked() if feature_mode == FEATURE_MODE_WEB else False,
            "download_exts": self._parse_csv_items(self.download_exts_edit.text()) if feature_mode == FEATURE_MODE_WEB else [],
            "extraction_engine": self.extract_engine_combo.currentData() if feature_mode == FEATURE_MODE_WEB else "auto",
            "auto_download_enabled": self.auto_download_chk.isChecked() if feature_mode == FEATURE_MODE_DOWNLOAD else False,
            "auto_download_source": self.auto_download_source_combo.currentData(),
            "auto_download_url_pattern": self.auto_download_pattern_edit.text().strip(),
            "auto_download_start_id": self.auto_download_start_spin.value(),
            "auto_download_end_id": self.auto_download_end_spin.value(),
            "auto_download_node": self.auto_download_node_edit.text().strip(),
            "auto_download_interval_ms": self.auto_download_interval_spin.value(),
            "auto_download_jitter_ms": self.auto_download_jitter_spin.value(),
            "auto_download_retries": self.auto_download_retry_spin.value(),
            "auto_download_max_failures": self.auto_download_fail_guard_spin.value(),
            "auto_download_output_dir": self.auto_download_dir_edit.text().strip(),
            "nga_export_enabled": self.nga_export_chk.isChecked() if feature_mode == FEATURE_MODE_NGA else False,
            "nga_target_uid": self.nga_uid_edit.text().strip(),
            "nga_target_user_kw": self.nga_user_kw_edit.text().strip(),
            "nga_page_start": self.nga_page_start_spin.value(),
            "nga_page_end": self.nga_page_end_spin.value(),
            "nga_collect_media": self.nga_collect_media_chk.isChecked(),
        }

        self.start_btn.setEnabled(False)
        self.stop_btn.setEnabled(True)
        self._crawl_results = []
        self._last_result_snapshot = None
        self._update_status("准备开始抓取...")

        self.trigger_crawl.emit(config)

    def _stop_crawl(self):
        if hasattr(self, "worker"):
            self.trigger_stop.emit()
        self.stop_btn.setEnabled(False)
        self._update_status("正在停止...")

    def _show_result(self, result):
        if not isinstance(result, dict):
            result = {"raw": result}
        if not hasattr(self, "_crawl_results"):
            self._crawl_results = []
        self._crawl_results.append(result)
        latest_mode = str(result.get("feature_mode", FEATURE_MODE_WEB) or FEATURE_MODE_WEB)
        aggregate = {
            "feature_mode": latest_mode,
            "crawl_pages": list(self._crawl_results),
            "latest_result": result,
            "page_count": len(self._crawl_results),
            "fetched_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }
        self._last_result_snapshot = aggregate
        self._render_result_views(aggregate, auto_switch=True)

    def _render_result_views(self, result, auto_switch=True):
        if not isinstance(result, dict):
            result = {"raw": result}

        self._fill_json_tree(result)
        self._fill_download_report(result)
        self._fill_nga_preview(result)

        if not auto_switch:
            return
        latest_result = result.get("latest_result") if isinstance(result.get("latest_result"), dict) else result
        feature_mode = str(latest_result.get("feature_mode", FEATURE_MODE_WEB) or FEATURE_MODE_WEB)
        if feature_mode == FEATURE_MODE_DOWNLOAD:
            self.result_stack.setCurrentIndex(1)
        elif feature_mode == FEATURE_MODE_NGA:
            nga_report = latest_result.get("nga_export", {})
            if isinstance(nga_report, dict) and nga_report.get("ok"):
                self.result_stack.setCurrentIndex(2)
            else:
                self.result_stack.setCurrentIndex(0)
        else:
            self.result_stack.setCurrentIndex(0)

    def _fill_json_tree(self, data):
        self.result_json_tree.clear()
        root = QTreeWidgetItem(["result", "object"])
        self.result_json_tree.addTopLevelItem(root)
        self._append_tree_item(root, data)
        root.setExpanded(True)

    def _append_tree_item(self, parent_item, value):
        if isinstance(value, dict):
            for key, val in value.items():
                child = self._new_tree_child(parent_item, str(key), val)
                self._append_tree_item(child, val)
            return
        if isinstance(value, list):
            for idx, val in enumerate(value):
                child = self._new_tree_child(parent_item, f"[{idx}]", val)
                self._append_tree_item(child, val)

    def _new_tree_child(self, parent_item, key, value):
        if isinstance(value, dict):
            text = f"object({len(value)})"
        elif isinstance(value, list):
            text = f"array({len(value)})"
        elif value is None:
            text = "null"
        else:
            text = str(value)
        child = QTreeWidgetItem([key, text])
        parent_item.addChild(child)
        return child

    def _fill_download_report(self, payload):
        items = []
        if isinstance(payload, dict) and isinstance(payload.get("crawl_pages"), list):
            for page in payload.get("crawl_pages", []):
                if not isinstance(page, dict):
                    continue
                report = page.get("auto_download", {})
                raw_items = report.get("items", []) if isinstance(report, dict) else []
                if isinstance(raw_items, list):
                    items.extend(raw_items)
        elif isinstance(payload, dict):
            report = payload.get("auto_download", payload)
            raw_items = report.get("items", []) if isinstance(report, dict) else []
            if isinstance(raw_items, list):
                items = raw_items
        self.download_report_table.setRowCount(len(items))
        for row, item in enumerate(items):
            payload = item if isinstance(item, dict) else {}
            ok = bool(payload.get("ok"))
            values = [
                str(payload.get("url", "")),
                "成功" if ok else "失败",
                str(payload.get("saved_path", "")),
                str(payload.get("size_bytes", "")),
                str(payload.get("error", "")),
            ]
            for col, value in enumerate(values):
                self.download_report_table.setItem(row, col, QTableWidgetItem(value))

    def _fill_nga_preview(self, payload):
        content = "暂无 NGA 导出预览。"
        report = {}
        if isinstance(payload, dict) and isinstance(payload.get("crawl_pages"), list):
            for page in reversed(payload.get("crawl_pages", [])):
                if not isinstance(page, dict):
                    continue
                candidate = page.get("nga_export", {})
                if isinstance(candidate, dict) and candidate.get("ok"):
                    report = candidate
                    break
            if not report and isinstance(payload.get("latest_result"), dict):
                report = payload["latest_result"].get("nga_export", {})
        elif isinstance(payload, dict):
            report = payload.get("nga_export", payload)

        if isinstance(report, dict):
            md_path = str(report.get("output_markdown", "") or "").strip()
            if report.get("ok") and md_path and os.path.isfile(md_path):
                try:
                    with open(md_path, "r", encoding="utf-8") as f:
                        content = f.read()
                except Exception as e:
                    content = f"读取 Markdown 失败: {e}"
            elif report.get("error"):
                content = f"NGA 导出未成功: {report.get('error')}"
        try:
            self.nga_preview_browser.setMarkdown(content)
        except Exception:
            self.nga_preview_browser.setPlainText(content)

    def _on_crawl_finished(self, message):
        if isinstance(self._last_result_snapshot, dict):
            self._save_history(self._last_result_snapshot)
            self._last_result_snapshot = None
        self._update_status(message)
        self.start_btn.setEnabled(True)
        self.stop_btn.setEnabled(False)

    def _update_status(self, text):
        self.status_label.setText(text)

    def _parse_selectors(self):
        rules = []
        raw = self.selector_edit.toPlainText().strip()
        if not raw:
            return rules
        for line in raw.splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if "=" not in line:
                continue
            field, rhs = line.split("=", 1)
            field = field.strip()
            rhs = rhs.strip()
            if not field or not rhs:
                continue
            selector = rhs
            extract = "text"
            attr = ""
            if "|" in rhs:
                selector, mode_part = rhs.split("|", 1)
                selector = selector.strip()
                mode_part = mode_part.strip().lower()
                if mode_part == "html":
                    extract = "html"
                elif mode_part.startswith("attr:"):
                    extract = "attr"
                    attr = mode_part.split(":", 1)[1].strip()
                else:
                    extract = "text"
            rules.append({
                "field": field,
                "selector": selector,
                "extract": extract,
                "attr": attr,
            })
        return rules

    @staticmethod
    def _parse_csv_items(text):
        if not text:
            return []
        items = []
        for raw_item in re.split(r"[,;\n]+", str(text)):
            item = raw_item.strip()
            if item:
                items.append(item)
        return items

    def _collect_template_payload(self):
        return {
            "feature_mode": self.feature_mode_combo.currentData() if hasattr(self, "feature_mode_combo") else FEATURE_MODE_WEB,
            "url": self.url_edit.text().strip(),
            "mode": self.mode_combo.currentData(),
            "method": self.method_combo.currentData(),
            "timeout": self.timeout_spin.value(),
            "retries": self.retry_spin.value(),
            "dynamic_wait_ms": self.dynamic_wait_spin.value(),
            "crawl_depth": self.crawl_depth_spin.value(),
            "follow_pattern": self.follow_pattern_edit.text().strip(),
            "proxy": self.proxy_edit.text().strip(),
            "cookie_text": self.cookie_edit.text().strip(),
            "header_text": self.header_edit.toPlainText(),
            "request_body": self.request_body_edit.toPlainText(),
            "selector_text": self.selector_edit.toPlainText(),
            "include_links": self.include_links_chk.isChecked(),
            "remove_selectors_text": self.remove_selectors_edit.text().strip(),
            "keep_tags_text": self.keep_tags_edit.text().strip(),
            "extract_download_links": self.extract_download_links_chk.isChecked(),
            "download_exts_text": self.download_exts_edit.text().strip(),
            "extraction_engine": self.extract_engine_combo.currentData(),
            "auto_download_enabled": self.auto_download_chk.isChecked(),
            "auto_download_source": self.auto_download_source_combo.currentData(),
            "auto_download_url_pattern": self.auto_download_pattern_edit.text().strip(),
            "auto_download_start_id": self.auto_download_start_spin.value(),
            "auto_download_end_id": self.auto_download_end_spin.value(),
            "auto_download_node": self.auto_download_node_edit.text().strip(),
            "auto_download_interval_ms": self.auto_download_interval_spin.value(),
            "auto_download_jitter_ms": self.auto_download_jitter_spin.value(),
            "auto_download_retries": self.auto_download_retry_spin.value(),
            "auto_download_max_failures": self.auto_download_fail_guard_spin.value(),
            "auto_download_output_dir": self.auto_download_dir_edit.text().strip(),
            "nga_export_enabled": self.nga_export_chk.isChecked(),
            "nga_target_uid": self.nga_uid_edit.text().strip(),
            "nga_target_user_kw": self.nga_user_kw_edit.text().strip(),
            "nga_page_start": self.nga_page_start_spin.value(),
            "nga_page_end": self.nga_page_end_spin.value(),
            "nga_collect_media": self.nga_collect_media_chk.isChecked(),
        }

    def _apply_template_payload(self, payload):
        self._set_combo_data(self.feature_mode_combo, payload.get("feature_mode", FEATURE_MODE_WEB))
        self.url_edit.setText(str(payload.get("url", "")))
        self._set_combo_data(self.mode_combo, payload.get("mode", MODE_STATIC))
        self._set_combo_data(self.method_combo, payload.get("method", METHOD_GET))
        self.timeout_spin.setValue(max(3, min(120, int(payload.get("timeout", 15)))))
        self.retry_spin.setValue(max(0, min(5, int(payload.get("retries", 1)))))
        self.dynamic_wait_spin.setValue(max(500, min(30000, int(payload.get("dynamic_wait_ms", 2500)))))
        self.crawl_depth_spin.setValue(max(0, min(10, int(payload.get("crawl_depth", 0)))))
        self.follow_pattern_edit.setText(str(payload.get("follow_pattern", "")))
        self.proxy_edit.setText(str(payload.get("proxy", "")))
        self.cookie_edit.setText(str(payload.get("cookie_text", "")))
        self.header_edit.setPlainText(str(payload.get("header_text", "")))
        self.request_body_edit.setPlainText(str(payload.get("request_body", "")))
        self.selector_edit.setPlainText(str(payload.get("selector_text", "")))
        self.include_links_chk.setChecked(bool(payload.get("include_links", True)))
        self.remove_selectors_edit.setText(str(payload.get("remove_selectors_text", "")))
        self.keep_tags_edit.setText(str(payload.get("keep_tags_text", "")))
        self.extract_download_links_chk.setChecked(bool(payload.get("extract_download_links", False)))
        self.download_exts_edit.setText(str(payload.get("download_exts_text", "")))
        self._set_combo_data(self.extract_engine_combo, payload.get("extraction_engine", "auto"))
        self.auto_download_chk.setChecked(bool(payload.get("auto_download_enabled", False)))
        self._set_combo_data(self.auto_download_source_combo, payload.get("auto_download_source", "result_links"))
        self.auto_download_pattern_edit.setText(str(payload.get("auto_download_url_pattern", "")))
        self.auto_download_start_spin.setValue(max(1, min(99999999, int(payload.get("auto_download_start_id", 1)))))
        self.auto_download_end_spin.setValue(max(1, min(99999999, int(payload.get("auto_download_end_id", 1)))))
        self.auto_download_node_edit.setText(str(payload.get("auto_download_node", "")))
        self.auto_download_interval_spin.setValue(max(500, min(60000, int(payload.get("auto_download_interval_ms", 2200)))))
        self.auto_download_jitter_spin.setValue(max(0, min(15000, int(payload.get("auto_download_jitter_ms", 800)))))
        self.auto_download_retry_spin.setValue(max(0, min(5, int(payload.get("auto_download_retries", 2)))))
        self.auto_download_fail_guard_spin.setValue(max(1, min(20, int(payload.get("auto_download_max_failures", 5)))))
        self.auto_download_dir_edit.setText(str(payload.get("auto_download_output_dir", "")))
        self._on_auto_download_toggled(self.auto_download_chk.isChecked())
        self.nga_export_chk.setChecked(bool(payload.get("nga_export_enabled", False)))
        self.nga_uid_edit.setText(str(payload.get("nga_target_uid", "")))
        self.nga_user_kw_edit.setText(str(payload.get("nga_target_user_kw", "")))
        self.nga_page_start_spin.setValue(max(1, min(99999, int(payload.get("nga_page_start", 1)))))
        self.nga_page_end_spin.setValue(max(0, min(99999, int(payload.get("nga_page_end", 0)))))
        self.nga_collect_media_chk.setChecked(bool(payload.get("nga_collect_media", True)))
        self._on_nga_export_toggled(self.nga_export_chk.isChecked())
        self._on_feature_mode_changed(0)
        self._on_mode_changed(0)

    @staticmethod
    def _set_combo_data(combo, value):
        for i in range(combo.count()):
            if combo.itemData(i) == value:
                combo.setCurrentIndex(i)
                return
        if combo.count() > 0:
            combo.setCurrentIndex(0)

    def _load_templates(self):
        self._templates = {}
        try:
            if os.path.isfile(CRAWLER_TEMPLATE_FILE):
                with open(CRAWLER_TEMPLATE_FILE, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict):
                    for name, payload in data.items():
                        if not isinstance(name, str) or not isinstance(payload, dict):
                            continue
                        self._templates[name] = payload
        except Exception:
            self._templates = {}
        self._refresh_template_combo()

    def _save_templates(self):
        os.makedirs(CRAWLER_DATA_DIR, exist_ok=True)
        temp_file = CRAWLER_TEMPLATE_FILE + ".tmp"
        with open(temp_file, "w", encoding="utf-8") as f:
            json.dump(self._templates, f, ensure_ascii=False, indent=2)
        os.replace(temp_file, CRAWLER_TEMPLATE_FILE)

    def _refresh_template_combo(self):
        current_name = self.template_combo.currentText().strip() if hasattr(self, "template_combo") else ""
        self.template_combo.blockSignals(True)
        self.template_combo.clear()
        for name in sorted(self._templates.keys()):
            self.template_combo.addItem(name)
        self.template_combo.setCurrentText(current_name)
        self.template_combo.blockSignals(False)

    def _save_template(self):
        name = self.template_combo.currentText().strip()
        if not name:
            name, ok = QInputDialog.getText(self, "保存模板", "请输入模板名称:")
            if not ok:
                return
            name = (name or "").strip()
        if not name:
            QMessageBox.warning(self, "提示", "模板名称不能为空。")
            return
        self._templates[name] = self._collect_template_payload()
        try:
            self._save_templates()
            self._refresh_template_combo()
            self.template_combo.setCurrentText(name)
            self._update_status(f"模板已保存: {name}")
        except Exception as e:
            QMessageBox.warning(self, "保存失败", f"模板保存失败: {e}")

    def _apply_template(self):
        name = self.template_combo.currentText().strip()
        payload = self._templates.get(name)
        if not payload:
            QMessageBox.information(self, "提示", "请选择已存在的模板。")
            return
        self._apply_template_payload(payload)
        self._update_status(f"已应用模板: {name}")

    def _delete_template(self):
        name = self.template_combo.currentText().strip()
        if not name or name not in self._templates:
            QMessageBox.information(self, "提示", "请选择要删除的模板。")
            return
        reply = QMessageBox.question(
            self,
            "确认删除",
            f"确定删除模板“{name}”吗？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        self._templates.pop(name, None)
        try:
            self._save_templates()
            self._refresh_template_combo()
            self._update_status(f"模板已删除: {name}")
        except Exception as e:
            QMessageBox.warning(self, "删除失败", f"模板删除失败: {e}")

    def _save_history(self, result):
        os.makedirs(CRAWLER_HISTORY_DIR, exist_ok=True)
        ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        file_name = f"{ts}_{uuid.uuid4().hex[:8]}.json"
        file_path = os.path.join(CRAWLER_HISTORY_DIR, file_name)
        try:
            with open(file_path, "w", encoding="utf-8") as f:
                json.dump(result, f, ensure_ascii=False, indent=2)
            self._cleanup_history()
        except Exception as e:
            self._update_status(f"历史保存失败: {e}")

    def _cleanup_history(self):
        try:
            files = []
            for fn in os.listdir(CRAWLER_HISTORY_DIR):
                if not fn.endswith(".json"):
                    continue
                path = os.path.join(CRAWLER_HISTORY_DIR, fn)
                if os.path.isfile(path):
                    files.append(path)
            files.sort(key=lambda p: os.path.getmtime(p), reverse=True)
            for old_file in files[CRAWLER_MAX_HISTORY:]:
                try:
                    os.remove(old_file)
                except Exception:
                    pass
        except Exception:
            pass

    def _load_latest_history(self):
        try:
            files = []
            for fn in os.listdir(CRAWLER_HISTORY_DIR):
                if fn.endswith(".json"):
                    p = os.path.join(CRAWLER_HISTORY_DIR, fn)
                    if os.path.isfile(p):
                        files.append(p)
            if not files:
                QMessageBox.information(self, "提示", "暂无抓取历史。")
                return
            files.sort(key=lambda p: os.path.getmtime(p), reverse=True)
            latest = files[0]
            with open(latest, "r", encoding="utf-8") as f:
                data = json.load(f)
            self._render_result_views(data, auto_switch=True)
            self._update_status(f"已载入最近结果: {os.path.basename(latest)}")
        except Exception as e:
            QMessageBox.warning(self, "载入失败", f"无法载入最近结果: {e}")

    def _open_history_dir(self):
        os.makedirs(CRAWLER_HISTORY_DIR, exist_ok=True)
        if not ShellGateway.open_folder(CRAWLER_HISTORY_DIR):
            QMessageBox.warning(self, "打开失败", f"无法打开历史记录目录：\n{CRAWLER_HISTORY_DIR}")
