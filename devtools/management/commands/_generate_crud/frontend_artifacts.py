#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""代码生成器：前端产物收集与生成后「后续步骤」提示。

自 `analysis` 平移（文件行数门禁）：本模块只管前端三件套 + 词条产物的路径规划、前端仓库根
解析，以及生成完成后的可复制命令清单。`AnalysisMixin` 继承本 mixin，命令行为与此前同源。
"""

import os
from pathlib import Path
from typing import TYPE_CHECKING, Any

from django.conf import settings


class FrontendArtifactsMixin:
    """前端产物与后续提示：路径规划不落盘，提示只输出文本。"""

    if TYPE_CHECKING:  # 宿主 Command（BaseCommand + 兄弟 mixin）提供的接口（mixin 模式）
        stdout: Any

        def _render_client_api(self, *args: Any, **kwargs: Any) -> Any: ...

        def _render_client_hook(self, *args: Any, **kwargs: Any) -> Any: ...

        def _render_client_page(self, *args: Any, **kwargs: Any) -> Any: ...

        def _client_locale(self, *args: Any, **kwargs: Any) -> dict[str, Any]: ...

        def _render_client_locale(self, *args: Any, **kwargs: Any) -> str: ...

        @staticmethod
        def _seed_relpath(*args: Any, **kwargs: Any) -> str: ...

    # --------------------------------------------------------------- 产物收集

    def _frontend_artifacts(self, ctx: dict[str, Any], options: dict[str, Any]) -> list[dict[str, Any]]:
        client_root = Path(options["frontend_root"]) if options["frontend_root"] else self._default_client_root()
        if client_root is None:
            return [
                {
                    "label": "前端页面",
                    "path": None,
                    "content": "".join(
                        [
                            self._render_client_api(ctx),
                            self._render_client_hook(ctx),
                            self._render_client_page(ctx),
                        ]
                    ),
                    "mode": "notice",
                    "key": f"frontend-{ctx['model_snake']}",
                    "notice": "未找到前端仓库根：设置 XADMIN_CLIENT_DIR、传 --frontend-root 或 --skip-frontend"
                    "（以下内容可手工复制）",
                }
            ]
        view_dir = client_root / "src" / ctx.get("frontend_folder", "views") / ctx["frontend_dir"]
        return [
            {
                "label": "前端页面",
                "path": view_dir / "index.vue",
                "content": self._render_client_page(ctx),
                "mode": "create",
                "key": f"client-page-{ctx['model_snake']}",
            },
            {
                "label": "前端 API",
                "path": view_dir / "utils" / "api.ts",
                "content": self._render_client_api(ctx),
                "mode": "create",
                "key": f"client-api-{ctx['model_snake']}",
            },
            {
                "label": "前端逻辑",
                "path": view_dir / "utils" / "hook.tsx",
                "content": self._render_client_hook(ctx),
                "mode": "create",
                "key": f"client-hook-{ctx['model_snake']}",
            },
            *[
                {
                    "label": f"前端词条（{locale}）",
                    "path": client_root / "locales" / f"{locale}.yaml",
                    "content": self._render_client_locale(ctx, locale),
                    "mode": "locale_yaml",
                    "key": f"client-locale-{locale}-{ctx['model_snake']}",
                    "locale": self._client_locale(ctx, locale),
                }
                for locale in ("zh-CN", "en")
            ],
        ]

    @staticmethod
    def _default_client_root() -> Path | None:
        """前端仓库根缺省解析：XADMIN_CLIENT_DIR 环境变量优先，其次同级 xadmin-client
        （对齐客户端 sync-contract.mjs 的 XADMIN_SERVER_DIR 覆盖口径）。

        显式设置的环境变量指向不存在目录时不回退同级缺省——按「未找到」降级为
        notice 产物，避免静默写进另一个根。
        """
        env_dir = os.environ.get("XADMIN_CLIENT_DIR")
        if env_dir:
            candidate = Path(env_dir)
            return candidate if candidate.is_dir() else None
        candidate = Path(settings.PROJECT_DIR).parent / "xadmin-client"
        return candidate if candidate.is_dir() else None

    # --------------------------------------------------------------- 后续步骤

    def _next_steps(self, ctx: dict[str, Any], options: dict[str, Any]) -> list[str]:
        """后续步骤清单（可复用：CLI 打印 / GUI 生成 NEXT_STEPS.md 同一口径）。

        口径与 docs/guide/first-module-30min.md 同步：权限点种子入库 →
        字段权限树（模型节点缺失时）→ 菜单与授权 → doctor 自检 →（可选）模块声明。
        --bootstrap 已代办的动作从清单中移除。
        """
        bootstrapped = (
            bool(options.get("bootstrap")) and not options.get("dry_run") and not options.get("skip_menu_seed")
        )
        steps: list[str] = []
        plugin = ctx.get("plugin")
        if plugin is not None:
            steps.append(
                f"插件装配：插件包 {plugin.app_dir.name} 由插件清单（{plugin.root.name}/plugin.json）"
                "与安装流程装配进 XADMIN_APPS，无需 --register-app（改后需重启进程）"
            )
        elif ctx["app_label"] in (getattr(settings, "XADMIN_APPS", None) or []):
            pass  # 本就注册（或本进程已加载新配置），无需提示
        elif ctx.get("app_registered"):
            steps.append(
                f'应用注册：已由 --register-app 写入 config.yml 的 XADMIN_APPS（含 "{ctx["app_label"]}"），重启进程后生效'
            )
        else:
            steps.append(
                f'应用注册：config.yml 的 XADMIN_APPS 加入 "{ctx["app_label"]}"（或重跑本命令加 --register-app；改后需重启进程）'
            )
        if not options["skip_menu_seed"] and not bootstrapped:
            seed = self._seed_relpath(ctx)
            steps.append(
                f"权限点与菜单入库：python manage.py loaddata {seed}"
                f"（menumeta 先于 menu；重跑本命令加 --bootstrap 更省事）"
            )
            if not ctx.get("model_label_pk"):
                steps.append(
                    "字段权限树：python manage.py sync_model_field 后加 --force 重跑本命令"
                    "（模型节点写回种子后字段权限才可用）"
                )
        if not bootstrapped:
            steps.append(f"菜单与授权：菜单管理里挂到目标目录；角色管理勾选 *:{ctx['component']} 权限点")
        if plugin is not None:
            steps.append(
                f"前端页面：产物在 src/{ctx['frontend_folder']}/{ctx['frontend_dir']}"
                "（pnpm check:menu-components 校验菜单种子与页面是否接线）"
            )
        steps.append("自检：python manage.py doctor（权限点缺口 / 依赖 / 契约一次看全）")
        if not options["with_module"]:
            steps.append("（可选）声明为可裁剪模块：重跑本命令加 --with-module，或 manage.py generate_module")
        return steps

    def _print_next_steps(self, ctx: dict[str, Any], options: dict[str, Any]) -> None:
        """生成后「后续步骤」清单：把散落教程里的手工动作收敛为可复制命令。"""
        steps = self._next_steps(ctx, options)
        lines: list[str] = ["", "后续步骤（命令在项目根执行）："] if steps else [""]
        lines.extend(f"  {index}) {text}" for index, text in enumerate(steps, start=1))
        lines.append("")
        lines.append("复核：关联字段 input_type 是否符合数据量（大数据量换 api-search-* 形态）；")
        lines.append("      菜单上级是否要挂到已有目录（--parent 或菜单管理里调整）。")
        self.stdout.write("\n".join(lines))
