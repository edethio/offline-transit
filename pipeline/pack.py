"""Writes pack files, meta.json and catalog.json, and reads packs back for checks."""
import base64
import gzip
import hashlib
import json
from pathlib import Path


def dumps(document):
    return json.dumps(document, ensure_ascii=False, separators=(",", ":"), sort_keys=False).encode()


def write_file(folder, name, document):
    """Compress reproducibly, so that equal content always has an equal hash."""
    data = gzip.compress(dumps(document), 9, mtime=0)
    data = data[:8] + b"\x02\x03" + data[10:]  # these two header bytes differ between Python versions
    return write_raw(folder, name, data)


def write_raw(folder, name, data):
    """Stores bytes as they are."""
    digest = hashlib.sha256(data).hexdigest()
    path = Path(folder) / "files" / f"{name}.{digest[:12]}.pack"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return {"path": f"../files/{path.name}", "size": len(data), "sha256": digest}


def entries(meta):
    """All files of a version, the parts of the street map included."""
    return [*meta["files"].values(), *meta.get("streets", {}).get("parts", [])]


def read_raw(meta_path, entry):
    data = (Path(meta_path).parent / entry["path"]).read_bytes()
    if len(data) != entry["size"] or hashlib.sha256(data).hexdigest() != entry["sha256"]:
        raise ValueError(f"damaged file {entry['path']}")
    return data


def read_file(meta_path, entry):
    return json.loads(gzip.decompress(read_raw(meta_path, entry)))


def undelta(values):
    total, out = 0, []
    for v in values:
        total += v
        out.append(total)
    return out


def service_positions(text, size):
    raw = base64.b64decode(text)
    return [i for i in range(size) if raw[i >> 3] >> (i & 7) & 1]


def raster_map(config):
    """Image tiles with their corners, from cities/<id>/<map.folder>/<image>."""
    images = []
    for item in config["map"]["images"]:
        data = (config["folder"] / item["file"]).read_bytes()
        images.append({"bbox": item["bbox"], "layer": item["layer"],
                       "type": "image/webp", "data": base64.b64encode(data).decode()})
    return {"schemaVersion": 1, "kind": "raster", "images": images}


def update_catalog(root, config, meta, meta_bytes, meta_path):
    entry = {
        "id": config["id"], "name": config["name"], "localName": config.get("localName", config["name"]),
        "country": config["country"], "bbox": config["bbox"], "version": meta["version"],
        "packSchema": meta["schemaVersion"], "validUntil": meta["validUntil"],
        "meta": {"path": meta_path, "size": len(meta_bytes), "sha256": hashlib.sha256(meta_bytes).hexdigest()},
        "downloadSize": {"timetable": sum(f["size"] for n, f in meta["files"].items() if n != "map"),
                         "map": meta["files"].get("map", {}).get("size", 0)},
    }
    if config.get("names"):
        entry["names"] = config["names"]
    add_to_catalog(root, entry)


def add_to_catalog(root, entry):
    path = Path(root) / "catalog.json"
    catalog = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"schemaVersion": 1, "cities": []}
    catalog["cities"] = sorted([c for c in catalog["cities"] if c["id"] != entry["id"]] + [entry],
                               key=lambda c: c["name"])
    path.write_text(json.dumps(catalog, ensure_ascii=False, indent=1), encoding="utf-8")
