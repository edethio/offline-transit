"""City configuration: cities/<id>/city.yml plus an optional adapter.py."""
import importlib.util
from pathlib import Path

import yaml

CITIES = Path(__file__).resolve().parent.parent / "cities"
NEEDED = ["name", "country", "bbox", "center", "timeZone", "locale", "feeds"]


def load_city(city_id, root=CITIES):
    folder = Path(root) / city_id
    config = yaml.safe_load((folder / "city.yml").read_text(encoding="utf-8"))
    missing = [k for k in NEEDED if k not in config]
    if missing:
        raise ValueError(f"city.yml of {city_id} lacks {', '.join(missing)}")
    config["id"], config["folder"] = city_id, folder
    return config


def published(root=CITIES):
    """The cities that belong on the server. `publish: false` marks drafts and tests."""
    return [p.parent.name for p in sorted(Path(root).glob("*/city.yml"))
            if (yaml.safe_load(p.read_text(encoding="utf-8")) or {}).get("publish", True)]


def load_adapter(config):
    path = config["folder"] / "adapter.py"
    if not path.exists():
        return None
    spec = importlib.util.spec_from_file_location(f"adapter_{config['id']}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module
