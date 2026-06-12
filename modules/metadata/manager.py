import asyncio
import os
import re
import difflib
from typing import List, Optional
from PyQt6.QtCore import QThread, pyqtSignal

from .models import GameMetadata
from .bangumi import BangumiFetcher
from .ymgal import YmgalFetcher
from .vndb import VndbFetcher
from .local import LocalFetcher

class MetadataManager:
    def __init__(self, data_dir: str = "data/cache"):
        self.bangumi = BangumiFetcher()
        self.ymgal = YmgalFetcher()
        self.vndb = VndbFetcher()

        # Paths for local data
        bangumi_path = os.path.join(data_dir, "bangumi_data.jsonl")
        ymgal_path = os.path.join(data_dir, "ymgal_data.jsonl")
        self.local = LocalFetcher(bangumi_path, ymgal_path)

        # Enable all by default, can be toggled
        self.sources = {
            "Bangumi": self.bangumi,
            "Ymgal": self.ymgal,
            "VNDB": self.vndb,
            "Local": self.local
        }

    async def search_all(self, keyword: str, source_filter: str = "全部") -> List[GameMetadata]:
        tasks = []
        for name, fetcher in self.sources.items():
            if source_filter != "全部" and name.lower() != source_filter.lower():
                continue
            tasks.append(self._safe_search(fetcher, keyword))

        # Run all searches concurrently
        if not tasks:
            return []

        results_list = await asyncio.gather(*tasks)

        # Flatten results
        all_results = []
        for res in results_list:
            all_results.extend(res)

        return self._sort_results(all_results, keyword)

    async def _safe_search(self, fetcher, keyword: str) -> List[GameMetadata]:
        try:
            return await fetcher.search(keyword)
        except Exception as e:
            print(f"Error fetching from {fetcher}: {e}")
            return []

    async def get_details(self, source: str, id: str) -> Optional[GameMetadata]:
        fetcher = self.sources.get(source)
        if not fetcher:
            return None
        try:
            return await fetcher.get_details(id)
        except Exception as e:
            print(f"Error getting details from {source}: {e}")
            return None

    def _sort_results(self, results: List[GameMetadata], keyword: str) -> List[GameMetadata]:
        # Sorting logic:
        # 1. Exact match on Data ID (if keyword looks like ID) - Not handled here but good practice
        # 2. Exact match on Title or TitleCN
        # 3. Partial match (handled by search) but prioritize StartsWith?
        # 4. Score

        keyword_lower = keyword.lower()

        def sort_key(item: GameMetadata):
            try:
                title_lower = item.title.lower() if item.title else ""
                title_cn_lower = (item.title_cn or "").lower()

                # Priority 0: Exact match
                is_exact = title_lower == keyword_lower or title_cn_lower == keyword_lower

                # Priority 1: Starts with
                # Must use bool() to ensure result is always boolean, not empty string
                starts_with = bool(title_lower.startswith(keyword_lower) or \
                              (title_cn_lower and title_cn_lower.startswith(keyword_lower)))

                # Normalize score
                score = item.score
                if score is None:
                    score = 0.0
                else:
                    try:
                        score = float(score)
                    except (ValueError, TypeError):
                        # print(f"DEBUG: Invalid score for {item.title}: {item.score} (Type: {type(item.score)})") # Uncomment for verbose
                        score = 0.0

                return (
                    is_exact,
                    starts_with,
                    score
                )
            except Exception as e:
                print(f"DEBUG: Error generating sort key for item: {item}. Error: {e}")
                return (False, False, 0.0)

        # Sort descending because we want High Score/True matches first
        try:
            return sorted(results, key=sort_key, reverse=True)
        except TypeError as e:
            print("===================================================")
            print(f"CRITICAL ERROR during sort: {e}")
            print("Dumping sort keys for debugging:")
            for item in results:
                try:
                    k = sort_key(item)
                    print(f"Item: {item.title} | Key: {k} | Types: {[type(x) for x in k]}")
                except:
                    pass
            print("===================================================")
            # Fallback: return unsorted or try simple sort
            return results


class MetadataWorker(QThread):
    search_finished = pyqtSignal(list)
    details_finished = pyqtSignal(object)

    def __init__(self, manager: MetadataManager):
        super().__init__()
        self.manager = manager
        self.keywords = []
        self.mode = "search" # search or details
        self.target_source = ""
        self.target_id = ""
        self.source_filter = "全部"

    def search(self, keyword: str, exe_filename: str = None, source: str = "全部"):
        self.keywords = self._generate_search_keywords(keyword, exe_filename)
        self.mode = "search"
        self.source_filter = source
        self.start()

    def _generate_search_keywords(self, title: str, exe_path: str) -> List[str]:
        """
        Generate search keywords based on title and exe filename.
        A. Folder name / Title (Original)
        B. Exe filename (Cleaned)
        If A and B are too similar, only use A.
        """
        base_title = str(title or "").strip()
        keywords = [base_title] if base_title else []
        if not exe_path:
            return keywords

        # B. Process Exe Filename
        # 1. Get filename without extension
        filename_with_ext = os.path.basename(exe_path)
        filename, _ = os.path.splitext(filename_with_ext)

        # 2. Replace understores with spaces
        clean_name = filename.replace('_', ' ')

        # 3. Remove version numbers / interference chars (Heuristic)
        # Remove patterns like v1.0, v1.02, 1.0.2, (v1.0), [1.0]
        # This regex looks for v followed by digits, or digits.digits
        clean_name = re.sub(r'\bv?(\d+\.)+\d+\b', '', clean_name) # 1.0.2, v1.0.2
        clean_name = re.sub(r'v\d+', '', clean_name, flags=re.IGNORECASE) # v1, v2023

        # Remove brackets often found in filenames like [ENG], (Patch)
        clean_name = re.sub(r'\[.*?\]', '', clean_name)
        clean_name = re.sub(r'\(.*?\)', '', clean_name)

        clean_name = clean_name.strip()

        # Avoid empty or very short names after cleaning
        if not clean_name or len(clean_name) < 2:
            return keywords

        if not base_title:
            return [clean_name]

        # Difference Check
        title_lower = base_title.lower()
        exe_lower = clean_name.lower()

        if title_lower == exe_lower:
            return keywords

        # Compute similarity
        ratio = difflib.SequenceMatcher(None, title_lower, exe_lower).ratio()

        # If similarity is not too high, add it. (Threshold 0.85)
        # If they are very different, we want to search both used.
        if ratio < 0.85:
            keywords.append(clean_name)

        return keywords

    def get_details(self, source: str, id: str):
        self.target_source = source
        self.target_id = id
        self.mode = "details"
        self.start()

    def run(self):
        # Create a new event loop for this thread
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)

        try:
            if self.mode == "search":
                # 2. Concurrent Search & Merge
                tasks = []
                for kw in self.keywords:
                    tasks.append(self.manager.search_all(kw, self.source_filter))

                # Execute all searches
                results_lists = loop.run_until_complete(asyncio.gather(*tasks))

                # Flatten
                all_results = []
                for lst in results_lists:
                    all_results.extend(lst)

                # Sort first (to keep best candidates at top for deduplication)
                # Using the first keyword (primary title) for sorting relevance
                primary_keyword = self.keywords[0] if self.keywords else ""
                sorted_results = self.manager._sort_results(all_results, primary_keyword)

                # 3. Deduplication
                unique_results = self._deduplicate(sorted_results)

                self.search_finished.emit(unique_results)

            elif self.mode == "details":
                result = loop.run_until_complete(self.manager.get_details(self.target_source, self.target_id))
                self.details_finished.emit(result)
        except Exception as e:
            print(f"MetadataWorker error: {e}")
            if self.mode == "search":
                self.search_finished.emit([])
            else:
                self.details_finished.emit(None)
        finally:
            loop.close()

    def _deduplicate(self, results):
        """
        Deduplicate results based on source and source_id.
        Preserves order (which is assumed to be sorted by relevance/score).
        """
        seen = set()
        unique = []
        for item in results:
            # Identifier: source + id
            uid = (item.source, item.source_id)
            if uid not in seen:
                seen.add(uid)
                unique.append(item)
        return unique
