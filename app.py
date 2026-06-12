import os
import json
import shutil
from pathlib import Path
from flask import Flask, jsonify, request, render_template, abort

app = Flask(__name__)

CONFIG_FILE = Path(__file__).parent / "config.json"

DEFAULT_CONFIG = {
    "source_folders": [
        "/media/box/Scyther/ROMs",
        "/media/box/blastoise/ROMs"
    ],
    "sync_folder": os.path.expanduser("~/.syncthingroms")
}

ROM_EXTENSIONS = {
    '.gba', '.gbc', '.gb', '.nes', '.sfc', '.smc', '.n64', '.z64', '.v64',
    '.nds', '.3ds', '.iso', '.cue', '.bin', '.rom', '.gg', '.smd',
    '.gen', '.pce', '.ws', '.wsc', '.ngp', '.ngc', '.cdi', '.chd', '.zip',
    '.7z', '.rvz', '.wbfs', '.xci', '.nsp', '.psp', '.pbp'
}

_rom_cache = None


def load_config():
    if CONFIG_FILE.exists():
        with open(CONFIG_FILE) as f:
            return json.load(f)
    cfg = DEFAULT_CONFIG.copy()
    save_config(cfg)
    return cfg


def save_config(config):
    with open(CONFIG_FILE, "w") as f:
        json.dump(config, f, indent=2)


def _scan_dir(dir_path, source_root, roms):
    try:
        entries = sorted(dir_path.iterdir(), key=lambda p: p.name.lower())
    except OSError:
        return
    for entry in entries:
        rel = entry.relative_to(source_root)
        parts = rel.parts
        console = parts[0] if len(parts) > 1 else "Other"
        ext = entry.suffix.lower()
        if entry.is_dir():
            if ext in ROM_EXTENSIONS:
                # Directory named like a ROM (e.g. game.xci/) — treat as one unit
                roms.append({
                    "id": str(entry),
                    "name": entry.name,
                    "console": console,
                    "rel_path": str(rel),
                    "source": str(source_root),
                    "full_path": str(entry),
                    "is_dir": True,
                })
            else:
                _scan_dir(entry, source_root, roms)
        elif entry.is_file() and ext in ROM_EXTENSIONS:
            roms.append({
                "id": str(entry),
                "name": entry.name,
                "console": console,
                "rel_path": str(rel),
                "source": str(source_root),
                "full_path": str(entry),
                "is_dir": False,
            })


def scan_roms(config):
    roms = []
    for source in config["source_folders"]:
        source_path = Path(source)
        if not source_path.exists():
            continue
        _scan_dir(source_path, source_path, roms)
    return roms


def get_roms():
    global _rom_cache
    if _rom_cache is None:
        _rom_cache = scan_roms(load_config())
    return _rom_cache


def invalidate_cache():
    global _rom_cache
    _rom_cache = None


def flat_sync_path(config, rel_path_str):
    """Always places items at console/basename, stripping intermediate subdirs."""
    parts = Path(rel_path_str.strip("/")).parts
    flat = Path(parts[0]) / parts[-1] if len(parts) > 1 else Path(rel_path_str)
    return Path(config["sync_folder"]) / flat


def sync_path_for(config, rom):
    return flat_sync_path(config, rom["rel_path"])


def is_rom_synced(config, rom):
    """True if the ROM exists at its flat sync path OR inside any folder-synced dir."""
    if flat_sync_path(config, rom["rel_path"]).exists():
        return True
    parts = Path(rom["rel_path"]).parts
    if len(parts) < 2:
        return False
    console_sync = Path(config["sync_folder"]) / parts[0]
    name = parts[-1]
    try:
        for subdir in console_sync.iterdir():
            if subdir.is_dir() and (subdir / name).exists():
                return True
    except OSError:
        pass
    return False


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/browse")
def api_browse():
    config = load_config()
    path_str = request.args.get("path", "").strip("/")

    # Is the current path itself folder-synced? (only meaningful for subfolders)
    current_folder_synced = False
    if path_str and "/" in path_str:
        sd = flat_sync_path(config, path_str)
        current_folder_synced = sd.is_dir() and any(sd.iterdir())

    folders = {}  # name → rel_path (deduplicated across sources)
    roms = []

    for source in config["source_folders"]:
        source_path = Path(source)
        target = (source_path / path_str) if path_str else source_path
        if not target.is_dir():
            continue
        try:
            entries = sorted(target.iterdir(), key=lambda p: p.name.lower())
        except OSError:
            continue
        for entry in entries:
            rel = entry.relative_to(source_path)
            ext = entry.suffix.lower()
            if entry.is_dir():
                if ext in ROM_EXTENSIONS:
                    synced = is_rom_synced(config, {"rel_path": str(rel)})
                    roms.append({
                        "id": str(entry),
                        "name": entry.name,
                        "rel_path": str(rel),
                        "full_path": str(entry),
                        "is_dir": True,
                        "synced": synced,
                    })
                elif entry.name not in folders:
                    sd = flat_sync_path(config, str(rel))
                    folder_synced = sd.is_dir() and any(sd.iterdir())
                    folders[entry.name] = {"path": str(rel), "synced": folder_synced}
            elif entry.is_file() and ext in ROM_EXTENSIONS:
                synced = is_rom_synced(config, {"rel_path": str(rel)})
                roms.append({
                    "id": str(entry),
                    "name": entry.name,
                    "rel_path": str(rel),
                    "full_path": str(entry),
                    "is_dir": False,
                    "synced": synced,
                })

    folder_list = [{"name": k, **v} for k, v in sorted(folders.items())]
    return jsonify({"folders": folder_list, "roms": roms, "folder_synced": current_folder_synced})


@app.route("/api/consoles")
def api_consoles():
    counts = {}
    for rom in get_roms():
        counts[rom["console"]] = counts.get(rom["console"], 0) + 1
    return jsonify(counts)


@app.route("/api/roms")
def api_roms():
    config = load_config()
    roms = get_roms()

    console = request.args.get("console", "").strip()
    search = request.args.get("search", "").strip().lower()

    if console:
        roms = [r for r in roms if r["console"] == console]
    elif search:
        roms = [r for r in roms if search in r["name"].lower()][:500]
    else:
        return jsonify([])

    result = []
    for rom in roms:
        r = rom.copy()
        r["synced"] = is_rom_synced(config, rom)
        result.append(r)
    return jsonify(result)


@app.route("/api/sync", methods=["POST"])
def api_sync_add():
    config = load_config()
    full_path = request.json.get("full_path")
    rom = next((r for r in get_roms() if r["full_path"] == full_path), None)
    if not rom:
        abort(404)
    dest = sync_path_for(config, rom)
    dest.parent.mkdir(parents=True, exist_ok=True)
    if rom.get("is_dir"):
        if dest.exists():
            shutil.rmtree(dest)
        shutil.copytree(rom["full_path"], dest)
    else:
        shutil.copy2(rom["full_path"], dest)
    return jsonify({"ok": True})


@app.route("/api/sync", methods=["DELETE"])
def api_sync_remove():
    config = load_config()
    data = request.json
    full_path = data.get("full_path")
    rel_path_direct = data.get("rel_path")

    if full_path:
        rom = next((r for r in get_roms() if r["full_path"] == full_path), None)
        if not rom:
            abort(404)
        dest = sync_path_for(config, rom)
        is_dir = rom.get("is_dir", False)
    elif rel_path_direct:
        dest = Path(config["sync_folder"]) / rel_path_direct
        is_dir = dest.is_dir()
    else:
        abort(400)

    if dest.exists():
        if is_dir:
            shutil.rmtree(dest)
        else:
            dest.unlink()
        try:
            dest.parent.rmdir()
        except OSError:
            pass
    return jsonify({"ok": True})


@app.route("/api/synced")
def api_synced():
    config = load_config()
    sync_root = Path(config["sync_folder"])
    if not sync_root.exists():
        return jsonify([])

    roms_by_rel = {r["rel_path"]: r for r in get_roms()}
    result = []

    def walk(dir_path):
        try:
            entries = sorted(dir_path.iterdir(), key=lambda p: p.name.lower())
        except OSError:
            return
        for entry in entries:
            rel = str(entry.relative_to(sync_root))
            ext = entry.suffix.lower()
            if entry.is_dir():
                if ext in ROM_EXTENSIONS:
                    result.append({
                        "name": entry.name,
                        "rel_path": rel,
                        "is_dir": True,
                        "orphaned": rel not in roms_by_rel,
                    })
                else:
                    walk(entry)
            elif entry.is_file():
                result.append({
                    "name": entry.name,
                    "rel_path": rel,
                    "is_dir": False,
                    "orphaned": rel not in roms_by_rel,
                })

    walk(sync_root)
    return jsonify(result)


@app.route("/api/sync-folder", methods=["POST"])
def api_sync_folder_add():
    config = load_config()
    rel_path = request.json.get("rel_path", "").strip("/")
    if not rel_path:
        abort(400)
    dest = flat_sync_path(config, rel_path)
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True, exist_ok=True)

    # Remove flat-synced copies of items that will live inside this folder
    parts = Path(rel_path).parts
    if len(parts) >= 2:
        console_sync = Path(config["sync_folder"]) / parts[0]
        for source in config["source_folders"]:
            src = Path(source) / rel_path
            if src.is_dir():
                for item in src.iterdir():
                    flat_copy = console_sync / item.name
                    if flat_copy.exists() and flat_copy.resolve() != (dest / item.name).resolve():
                        if flat_copy.is_dir():
                            shutil.rmtree(flat_copy)
                        else:
                            flat_copy.unlink()

    copied = 0
    for source in config["source_folders"]:
        src = Path(source) / rel_path
        if src.is_dir():
            shutil.copytree(src, dest, dirs_exist_ok=True)
            copied += 1
    return jsonify({"ok": True, "sources": copied})


@app.route("/api/sync-folder", methods=["DELETE"])
def api_sync_folder_remove():
    config = load_config()
    rel_path = request.json.get("rel_path", "").strip("/")
    if not rel_path:
        abort(400)
    dest = flat_sync_path(config, rel_path)
    if dest.is_dir():
        shutil.rmtree(dest)
    return jsonify({"ok": True})


@app.route("/api/rescan", methods=["POST"])
def api_rescan():
    invalidate_cache()
    roms = get_roms()
    return jsonify({"ok": True, "count": len(roms)})


@app.route("/api/config", methods=["GET"])
def api_get_config():
    return jsonify(load_config())


@app.route("/api/config/folders", methods=["POST"])
def api_add_folder():
    config = load_config()
    folder = request.json.get("folder", "").strip()
    if not folder:
        abort(400)
    if folder not in config["source_folders"]:
        config["source_folders"].append(folder)
        save_config(config)
        invalidate_cache()
    return jsonify(config)


@app.route("/api/config/folders", methods=["DELETE"])
def api_remove_folder():
    config = load_config()
    folder = request.json.get("folder", "").strip()
    if folder in config["source_folders"]:
        config["source_folders"].remove(folder)
        save_config(config)
        invalidate_cache()
    return jsonify(config)


if __name__ == "__main__":
    config = load_config()
    Path(config["sync_folder"]).mkdir(parents=True, exist_ok=True)
    app.run(host="0.0.0.0", port=5000, debug=False)
