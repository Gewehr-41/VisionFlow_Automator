"""Template file operations and reference updates shared by the asset library."""
from copy import deepcopy
from pathlib import Path
import re
import os
import tempfile
import zipfile

IMAGE_SUFFIXES = {'.png', '.jpg', '.jpeg', '.bmp', '.webp'}


def import_templates(folder, paths):
    """Import images or ZIP members as PNG, preserving names without overwrites."""
    from PySide6.QtGui import QImage
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    occupied = {path.name.casefold() for path in folder.iterdir()}
    imported, failures = [], []

    def save(image, filename, label):
        if image.isNull():
            failures.append(f"{label} — 无法读取图片")
            return
        stem = Path(filename.replace('\\', '/')).stem
        stem = re.sub(r'[<>:"/\\|?*\x00-\x1f,，]', '_', stem).strip().rstrip('.') or '模板'
        try:
            template_path(folder, stem)
        except ValueError:
            stem = '模板_' + stem
        name, suffix = stem, 2
        while (name + '.png').casefold() in occupied:
            name = f'{stem}_{suffix}'
            suffix += 1
        destination = template_path(folder, name)
        if not image.save(str(destination), 'PNG'):
            destination.unlink(missing_ok=True)
            failures.append(f"{label} — 保存失败")
            return
        occupied.add(destination.name.casefold())
        imported.append(name)

    for path in map(Path, paths):
        if path.suffix.lower() != '.zip':
            save(QImage(str(path)), path.name, str(path))
            continue
        try:
            with zipfile.ZipFile(path) as archive:
                members = [m for m in archive.infolist()
                           if not m.is_dir() and Path(m.filename).suffix.lower() in IMAGE_SUFFIXES]
                if not members:
                    failures.append(f"{path.name} — 压缩包内没有支持的图片")
                # Read image bytes only. Archive paths are never extracted to disk.
                total = 0
                for member in members:
                    label = f'{path.name} / {member.filename}'
                    if member.file_size > 64 * 1024 * 1024 or total + member.file_size > 512 * 1024 * 1024:
                        failures.append(f'{label} — 图片数据超过导入大小限制')
                        continue
                    total += member.file_size
                    try:
                        save(QImage.fromData(archive.read(member)), member.filename, label)
                    except (OSError, ValueError, RuntimeError, zipfile.BadZipFile, NotImplementedError) as exc:
                        failures.append(f'{label} — {exc}')
        except (OSError, ValueError, zipfile.BadZipFile) as exc:
            failures.append(f'{path.name} — {exc}')
    return imported, failures


def export_templates(folder, names, destination):
    """Write a ZIP atomically so failed exports leave existing archives intact."""
    sources = [template_path(folder, name) for name in dict.fromkeys(names)]
    if not sources:
        raise ValueError('请先选择要导出的模板。')
    for source in sources:
        if not source.is_file():
            raise FileNotFoundError(str(source))
    destination = Path(destination)
    descriptor, temporary = tempfile.mkstemp(suffix='.zip', dir=destination.parent)
    os.close(descriptor)
    try:
        with zipfile.ZipFile(temporary, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
            for source in sources:
                archive.write(source, arcname=source.name)
        os.replace(temporary, destination)
    finally:
        Path(temporary).unlink(missing_ok=True)

FIELDS = frozenset({"template", "templates", "next_template", "next_templates",
                    "stage_templates", "condition_template", "condition_templates",
                    "event_template", "back_to_menu_template", "reward_confirm_template"})


def replace_names(value, old, new):
    if isinstance(value, str):
        return re.sub(r"[^,，]+", lambda m: m.group().replace(old, new)
                      if m.group().strip() == old else m.group(), value)
    if isinstance(value, list):
        return [replace_names(item, old, new) for item in value]
    if isinstance(value, tuple):
        return tuple(replace_names(item, old, new) for item in value)
    return value


def rename_references(data, old, new):
    if isinstance(data, dict):
        event = data.get("event_template")
        for key, value in list(data.items()):
            if key in FIELDS:
                data[key] = replace_names(value, old, new)
            else:
                rename_references(value, old, new)
        if event in (None, "", old) and data.get("type") == "event" and data.get("key") == old:
            data["key"] = new
    elif isinstance(data, (list, tuple)):
        for value in data:
            rename_references(value, old, new)


def template_path(folder, name):
    name = str(name)
    if (not name or name != name.strip() or name.endswith('.') or
            re.search(r'[<>:"/\\|?*\x00-\x1f,，]', name) or name in {'.', '..'} or
            re.fullmatch(r'(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\..*)?', name, re.I)):
        raise ValueError("名称不可为空，也不能包含路径、逗号、特殊字符或 Windows 保留名称。")
    return Path(folder) / (name + '.png')


def rename_template(folder, old, new, containers, persist):
    """Rename the file and supplied live data, rolling back if persistence fails."""
    source, dest = template_path(folder, old), template_path(folder, new)
    if old == new:
        return
    if any(path.name.casefold() == dest.name.casefold() for path in Path(folder).iterdir()):
        raise ValueError("同名模板已存在，请使用其他名称。")
    unique = {id(data): data for data in containers if isinstance(data, (dict, list))}
    backups = [(data, deepcopy(data)) for data in unique.values()]
    source.rename(dest)
    try:
        for data in unique.values():
            rename_references(data, old, new)
        persist()
    except Exception:
        for data, backup in backups:
            if isinstance(data, dict):
                data.clear()
                data.update(backup)
            else:
                data[:] = backup
        dest.rename(source)
        raise


def delete_templates(folder, names):
    """Permanently delete selected templates, reporting any files that fail."""
    sources = [template_path(folder, name) for name in dict.fromkeys(names)]
    if not sources:
        return None
    for source in sources:
        if not source.is_file():
            raise FileNotFoundError(str(source))
    failures = []
    for source in sources:
        try:
            source.unlink()
        except OSError as exc:
            failures.append(f"{source.name} — {exc}")
    if failures:
        deleted = len(sources) - len(failures)
        raise OSError(f"已删除 {deleted} 个模板，以下文件删除失败。\n" + "\n".join(failures))
