#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""按归属把种子行分发到各层并落盘（导入/导出共用的唯一实现）。

两个调用方：

- ``manage.py seed_split``：把**现有种子文件**重排到各层（不连库）；
- ``manage.py dump_init_json --split-apps``：把**库里的行**导出到各层。

两者共用 :func:`bucket_rows` 与 :func:`write_buckets`，因此「归属口径」只存在一份——
否则导出与导入各写一套规则，迟早出现「导出到 A 层、导入从 B 层读」的错位。
"""

import json
from collections import defaultdict
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from django.conf import settings

from .types import KIND_CONTRACT, KIND_GENERATED, PLATFORM, SeedManifest, SeedPlanError

# 可归属的六类种子：模型 → (文件名, kind, 层内顺序)。顺序复刻历史装载序
# （菜单元数据先于菜单、字段白名单先于字段树）。
SPLIT_MODELS: dict[str, tuple[str, str, int]] = {
    "system.menumeta": ("menumeta.json", KIND_CONTRACT, 10),
    "system.menu": ("menu.json", KIND_CONTRACT, 20),
    "system.systemconfig": ("systemconfig.json", KIND_CONTRACT, 30),
    "system.datadict": ("datadict.json", KIND_CONTRACT, 40),
    "system.fieldpermission": ("fieldpermission.json", KIND_CONTRACT, 50),
    "system.modellabelfield": ("modellabelfield.json", KIND_GENERATED, 60),
}

Bucket = dict[str, dict[str, list[dict[str, Any]]]]


def bucket_rows(
    rows_by_model: Mapping[str, Iterable[dict[str, Any]]],
    manifests: Mapping[str, SeedManifest],
    *,
    selected: Iterable[str] | None = None,
) -> Bucket:
    """按归属把行分到各层。

    ``selected`` 为 ``None`` 表示全量导出；给出应用集合时，**平台层共享行始终包含**，
    未选中的应用整层跳过（导出补丁而不是整库 dump）。
    """

    from .ownership import row_owners

    wanted = set(selected) if selected is not None else None
    splittable = {model: list(rows) for model, rows in rows_by_model.items() if model in SPLIT_MODELS}
    owners = row_owners(splittable, dict(manifests))

    buckets: Bucket = defaultdict(lambda: defaultdict(list))
    for model, rows in rows_by_model.items():
        if model not in SPLIT_MODELS:
            # 平台级模型（角色/部门/站点配置/登录策略/数据权限）不参与归属拆分
            buckets[PLATFORM][model] = list(rows)
            continue
        for row in rows:
            owner = owners.get(model, {}).get(str(row.get("pk") or ""), PLATFORM)
            if owner != PLATFORM and wanted is not None and owner not in wanted:
                continue
            buckets[owner][model].append(row)
    return buckets


def write_buckets(
    buckets: Bucket,
    *,
    root: Path | str | None = None,
    manifests: Mapping[str, SeedManifest] | None = None,
    layers: Iterable[str] | None = None,
) -> list[Path]:
    """把分好的行写回各层文件（``root`` 供导出到自定义目录/测试使用）。

    ``layers`` 是本次允许写盘的层（缺省只有分到行的层）：某层该模型的行全部迁走后，
    该层仍要落一个**空列表文件**——否则旧行留在原层，下次装载会把它当成归属层之外的
    副本（同主键跨层，谁生效取决于装载顺序）。从未承载过该模型的层不产生空文件。
    """

    base = Path(root) if root is not None else Path(settings.PROJECT_DIR)
    targets = sorted(set(layers) if layers is not None else set(buckets))
    written: list[Path] = []
    for app in targets:
        model_rows = buckets.get(app, {})
        for model, rows in model_rows.items():
            written.append(write_layer_model(base, app, model, rows, manifests=manifests))
        # 迁空层：本层此前承载过该模型（规范文件在盘上或清单登记），本次一行不剩
        for model in SPLIT_MODELS:
            if model in model_rows or not layer_holds(base, app, model, manifests=manifests):
                continue
            written.append(write_layer_model(base, app, model, [], manifests=manifests))
    return written


def layer_holds(
    base: Path,
    app: str,
    model: str,
    *,
    manifests: Mapping[str, SeedManifest] | None = None,
) -> bool:
    """该层此前是否承载过这个模型（规范文件在盘上，或清单里登记了同模型文件）。"""

    if _layer_file(base, app, _filename(model)).is_file():
        return True
    manifest = (manifests or {}).get(app)
    return manifest is not None and any(spec.model == model for spec in manifest.files)


def drop_layer_rows(
    base: Path,
    app: str,
    model: str,
    pks: Iterable[str],
    *,
    manifests: Mapping[str, SeedManifest] | None = None,
) -> Path | None:
    """从某层同模型文件里移除指定主键的行（归属漂移后的旧层副本）。

    只删该层的副本、保留同层其它行；文件不存在或没有命中时返回 ``None``。
    """

    path = _layer_file(base, app, _filename(model))
    if not path.is_file():
        return None
    try:
        rows = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(rows, list):
        return None
    wanted = {str(pk) for pk in pks}
    kept = [row for row in rows if not isinstance(row, dict) or str(row.get("pk")) not in wanted]
    if len(kept) == len(rows):
        return None
    return write_layer_model(base, app, model, kept, manifests=manifests)


def write_layer_model(
    base: Path,
    app: str,
    model: str,
    rows: Iterable[dict[str, Any]],
    *,
    manifests: Mapping[str, SeedManifest] | None = None,
    merge: bool = False,
) -> Path:
    """把某层某模型的行写入**规范文件名**，并收敛同模型的其它文件。

    规范文件名（``menu.json`` / ``menumeta.json`` / ``modellabelfield.json`` …）是分层工具的
    唯一落点；生成器早期写过的 ``menu_<model>.json`` 等按模型拆分的文件在 manifest 里
    仍以同模型登记，会造成「同层同主键出现两份」（``SEED_PK_DUPLICATE``）。这里统一处理：

    - ``merge=False``（``seed_split`` / 导出）：``rows`` 是权威全集，直接覆盖规范文件；
    - ``merge=True``（按变更回写种子）：先与规范文件已有行按主键合并，再吸收兄弟文件里
      尚未出现在规范文件的旧行（一次性迁移），随后清空兄弟文件并从清单移除。
    """

    path = _layer_file(base, app, _filename(model))
    data = list(rows)
    siblings = _sibling_entries(path, model)
    if merge:
        data = _merge_rows(path, data)
        data = _absorb_siblings(siblings, data)
    # 清单先落（损坏即 fail-closed），再写行文件：反序会在清单解析失败时留下
    # 「行已写盘、清单未登记」的半迁移状态，下次装载直接读不到这些行
    if model in SPLIT_MODELS:
        sync_manifest(
            path.parent / "manifest.json",
            model,
            kept=bool(data),
            app=app,
            manifests=manifests,
            removed={item.name for item in siblings},
        )
    write_rows(path, data)
    for sibling in siblings:
        write_rows(sibling, [])
    return path


def _merge_rows(path: Path, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """与现有规范文件按主键合并（原地替换、新行追加）。"""

    if not path.is_file():
        return rows
    try:
        existing = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return rows
    if not isinstance(existing, list):
        return rows
    index = {str(item.get("pk")): position for position, item in enumerate(existing)}
    for row in rows:
        pk = str(row.get("pk"))
        if pk in index:
            existing[index[pk]] = row
        else:
            existing.append(row)
    return existing


def _absorb_siblings(siblings: list[Path], rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """把兄弟文件里尚未出现在规范文件的行迁移过来（不覆盖同主键的新内容）。"""

    seen = {str(item.get("pk")) for item in rows}
    for sibling in siblings:
        if not sibling.is_file():
            continue
        try:
            extra = json.loads(sibling.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(extra, list):
            continue
        for item in extra:
            pk = str(item.get("pk"))
            if pk not in seen:
                rows.append(item)
                seen.add(pk)
    return rows


def _sibling_entries(path: Path, model: str) -> list[Path]:
    """同层清单里登记的「同模型、非规范文件名」的种子文件（遗留的按模型拆分产物）。"""

    manifest_path = path.parent / "manifest.json"
    if not manifest_path.is_file():
        return []
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    entries = manifest.get("files")
    if not isinstance(entries, list):
        return []
    siblings: list[Path] = []
    for entry in entries:
        if not isinstance(entry, dict) or entry.get("model") != model:
            continue
        name = entry.get("name")
        if not isinstance(name, str) or name == path.name:
            continue
        candidate = path.parent / name
        if candidate.is_file():
            siblings.append(candidate)
    return siblings


def write_rows(path: Path, rows: Iterable[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(list(rows), ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


def _filename(model: str) -> str:
    if model in SPLIT_MODELS:
        return SPLIT_MODELS[model][0]
    return f"{model.split('.')[-1]}.json"


def _layer_file(base: Path, app: str, filename: str) -> Path:
    if app == PLATFORM:
        return base / "loadjson" / filename
    return _app_dir(base, app) / "seeds" / filename


def _app_dir(base: Path, app: str) -> Path:
    """应用层目录：已注册 app 按其源码相对路径映射到 ``base``（工作区成员在 packages/ 内）。"""
    from django.apps import apps as django_apps

    try:
        config = django_apps.get_app_config(app)
        relative = Path(config.path).resolve().relative_to(Path(settings.PROJECT_DIR).resolve())
    except (LookupError, ValueError):
        return base / app
    return base / relative


def sync_manifest(
    path: Path,
    model: str,
    *,
    kept: bool,
    app: str,
    manifests: Mapping[str, SeedManifest] | None,
    removed: Iterable[str] = (),
) -> None:
    """把已落地的模型写进清单 ``files``（保留 grants 等其它声明）。

    ``removed`` 是本次已收敛掉的兄弟文件名（同模型的旧拆分产物），一并从清单移除。
    """

    if not path.is_file():
        template = (manifests or {}).get(app)
        if template is None:
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        # 新建清单必须完整继承模板的归属声明（config_keys / dict_codes / menu_roots /
        # grants）：只复制 depends/url_prefixes 会让导出补丁层再校验时判「未归属」
        payload: dict[str, Any] = {
            "version": 1,
            "app": app,
            "depends": list(template.depends),
            "url_prefixes": list(template.url_prefixes),
            "menu_roots": list(template.menu_roots),
            "config_keys": list(template.config_keys),
            "dict_codes": list(template.dict_codes),
            "files": [],
        }
        if template.grants is not None:
            payload["grants"] = template.grants.path.name
        if template.sample:
            payload["sample"] = []
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        # 清单损坏必须 fail-closed（含路径）：调用方先行解析、后写行文件，
        # 不会留下「行挪了、清单没改」的半迁移状态
        raise SeedPlanError(f"种子清单无法解析：{path}（{exc}）") from exc
    if not isinstance(manifest, dict):
        raise SeedPlanError(f"种子清单顶层必须是对象：{path}")
    filename, kind, order = SPLIT_MODELS[model]
    dropped = {*removed, filename}
    entries = [item for item in manifest.get("files", []) if item.get("name") not in dropped]
    if kept:
        entries.append({"name": filename, "model": model, "kind": kind, "order": order})
    manifest["files"] = sorted(entries, key=lambda item: (item.get("order", 900), item.get("name", "")))
    path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
