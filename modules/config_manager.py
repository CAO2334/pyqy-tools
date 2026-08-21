import os
import json
import shutil
import sys


# Define base paths
if getattr(sys, 'frozen', False):
    BASE_DIR = os.path.dirname(sys.executable)
    # Handle _internal folder for onedir mode in PyInstaller
    if not os.path.exists(os.path.join(BASE_DIR, 'data')) and os.path.exists(os.path.join(os.path.dirname(BASE_DIR), 'data')):
        BASE_DIR = os.path.dirname(BASE_DIR)
else:
    # modules/config_manager.py -> modules/ -> project_root
    BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

DATA_DIR = os.path.join(BASE_DIR, 'data')
CACHE_DIR = os.path.join(DATA_DIR, 'cache')
COVERS_DIR = os.path.join(DATA_DIR, 'covers')
CONFIG_DIR = os.path.join(DATA_DIR, 'config')
ANIPIC_CACHE_DIR = os.path.join(CACHE_DIR, 'anipic')
ANITABI_CACHE_DIR = os.path.join(CACHE_DIR, 'anitabi')
CALENDAR_CACHE_DIR = os.path.join(CACHE_DIR, 'calendar')
STATE_FILE = os.path.join(CONFIG_DIR, 'state.json')
LAUNCHER_CONFIG_FILE = os.path.join(CONFIG_DIR, 'launcher_apps.json')
APP_CONFIG_FILE = os.path.join(CACHE_DIR, 'config.json')


class ConfigManager:
    def __init__(self):
        self.config = {
            "search_extensions": ['.xp3', '.arc', '.dat', '.ini', '.dll', '.txt', '.pac', '.noa', '.sh', '.bin', '.pck'],
            "recursive_search": False,
            "magpie_path": "",
            "le_default_path": "",
            "overwrite_names": False
        }
        self.load_config()

    def load_config(self):
        if os.path.exists(APP_CONFIG_FILE):
            try:
                with open(APP_CONFIG_FILE, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                    self.config.update(data)
            except Exception as e:
                print(f"Error loading config: {e}")

    def save_config(self):
        os.makedirs(CACHE_DIR, exist_ok=True)
        try:
            with open(APP_CONFIG_FILE, 'w', encoding='utf-8') as f:
                json.dump(self.config, f, indent=4, ensure_ascii=False)
        except Exception as e:
            print(f"Error saving config: {e}")

    def get(self, key, default=None):
        return self.config.get(key, default)

    def set(self, key, value):
        self.config[key] = value
        self.save_config()

class StateManager:
    _instance = None
    _state = {}

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super(StateManager, cls).__new__(cls)
            cls._instance.load_state()
        return cls._instance

    def load_state(self):
        if os.path.exists(STATE_FILE):
            try:
                with open(STATE_FILE, 'r', encoding='utf-8') as f:
                    self._state = json.load(f)
            except Exception:
                self._state = {}
        else:
            self._state = {}

    def save_state(self):
        os.makedirs(CONFIG_DIR, exist_ok=True)
        try:
            with open(STATE_FILE, 'w', encoding='utf-8') as f:
                json.dump(self._state, f, indent=4)
        except Exception as e:
            print(f"Error saving state: {e}")

    def get_last_path(self, key, default=""):
        path = self._state.get(f"last_path_{key}", default)
        if path and os.path.exists(path):
            return path
        return default

    def set_last_path(self, key, path):
        if path:
             if os.path.isfile(path):
                 path = os.path.dirname(path)
             self._state[f"last_path_{key}"] = path
             self.save_state()


def get_proxy_config():
    """
    Get proxy configuration from the global game library config.
    Returns a dict suitable for requests library, or None if proxy is disabled.
    """
    try:
        # Try to read from the game library config
        config_file = os.path.join(CACHE_DIR, 'config.json')
        if os.path.exists(config_file):
            with open(config_file, 'r', encoding='utf-8') as f:
                config = json.load(f)

            if config.get('use_proxy', False):
                host = config.get('proxy_host', '127.0.0.1')
                port = config.get('proxy_port', 7890)
                proxy_url = f"http://{host}:{port}"
                return {
                    "http": proxy_url,
                    "https": proxy_url
                }
    except Exception as e:
        print(f"Error reading proxy config: {e}")

    return None


def ensure_dirs():
    os.makedirs(DATA_DIR, exist_ok=True)
    os.makedirs(CACHE_DIR, exist_ok=True)
    os.makedirs(COVERS_DIR, exist_ok=True)
    os.makedirs(CONFIG_DIR, exist_ok=True)
    os.makedirs(ANIPIC_CACHE_DIR, exist_ok=True)
    os.makedirs(ANITABI_CACHE_DIR, exist_ok=True)
    os.makedirs(CALENDAR_CACHE_DIR, exist_ok=True)
def migrate_data():
    ensure_dirs()

    files_to_move = {
        'anime_manager.json': CACHE_DIR,
        'asmr_manager.json': CACHE_DIR,
        'character_cache.json': CACHE_DIR,
        'subject_cache.json': CACHE_DIR,
        'launcher_apps.json': CACHE_DIR,
    }

    modules_dir = os.path.dirname(os.path.abspath(__file__))

    for filename, target_dir in files_to_move.items():
        old_path = os.path.join(modules_dir, filename)
        new_path = os.path.join(target_dir, filename)

        if os.path.exists(old_path) and not os.path.exists(new_path):
            try:
                shutil.move(old_path, new_path)
                print(f"Migrated {filename} to {new_path}")
            except Exception as e:
                print(f"Error migrating {filename}: {e}")

        # Fix paths in asmr_manager.json
        if filename == 'asmr_manager.json':
            # Check either new_path or old_path (if it wasn't moved because it already existed)
            target_json = new_path if os.path.exists(new_path) else old_path
            if os.path.exists(target_json):
                fix_asmr_paths(target_json)

    # Move _asmr_covers to COVERS_DIR
    old_covers_dir = os.path.join(modules_dir, '_asmr_covers')
    if os.path.exists(old_covers_dir):
        for item in os.listdir(old_covers_dir):
            s = os.path.join(old_covers_dir, item)
            d = os.path.join(COVERS_DIR, item)
            if os.path.isfile(s):
                # Only move if not exists, or overwrite? user said optimize, moving is better.
                if not os.path.exists(d):
                    try:
                        shutil.move(s, d)
                    except Exception as e:
                        print(f"Failed to move cover {s}: {e}")

        # Try removing old dir
        try:
            if not os.listdir(old_covers_dir):
                os.rmdir(old_covers_dir)
        except:
            pass

def fix_asmr_paths(json_path):
    try:
        with open(json_path, 'r', encoding='utf-8') as f:
            data = json.load(f)

        modified = False

        # Data seems to be a list of objects based on usage
        items = data if isinstance(data, list) else []
        if isinstance(data, dict) and "items" in data: items = data["items"] # Just in case

        if items:
             for item in items:
                 if "cover_path" in item:
                     cp = item["cover_path"]
                     if cp and "_asmr_covers" in cp:
                        basename = os.path.basename(cp)
                        new_cp = os.path.join(COVERS_DIR, basename)
                        # Normalize path separators
                        new_cp = os.path.normpath(new_cp)
                        if item["cover_path"] != new_cp:
                            item["cover_path"] = new_cp
                            modified = True

        if modified:
            with open(json_path, 'w', encoding='utf-8') as f:
                json.dump(data, f, indent=4, ensure_ascii=False)

    except Exception as e:
        print(f"Error fixing paths in {json_path}: {e}")

