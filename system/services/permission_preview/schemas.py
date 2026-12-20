"""权限预览端点的 OpenAPI 响应 schema 声明。

仅服务 drf-spectacular 文档生成与前后端契约（docs/schema/openapi.json），
不参与任何运行时逻辑。字段形状以 previews.py / queries.py / decode.py /
trial_data.py / trial_field.py 的实际返回字典为唯一事实源；修改运行时返回
结构时必须同步本模块。
"""

from typing import Any

from drf_spectacular.plumbing import build_array_type, build_basic_type, build_object_type
from drf_spectacular.types import OpenApiTypes

from common.swagger.utils import get_default_response_schema


def _nullable(schema: dict[str, Any], description: str = "") -> dict[str, Any]:
    """标记可空字段（OpenAPI 3.0 nullable 口径）。"""
    result = {**schema, "nullable": True}
    if description:
        result["description"] = description
    return result


def _basic(openapi_type: OpenApiTypes, description: str = "", nullable: bool = False) -> dict[str, Any]:
    schema: dict[str, Any] = dict(build_basic_type(openapi_type) or {})
    if description:
        schema["description"] = description
    if nullable:
        schema["nullable"] = True
    return schema


def _str(description: str = "", nullable: bool = False) -> dict[str, Any]:
    return _basic(OpenApiTypes.STR, description, nullable)


def _int(description: str = "") -> dict[str, Any]:
    return _basic(OpenApiTypes.INT, description)


def _number(description: str = "") -> dict[str, Any]:
    return _basic(OpenApiTypes.NUMBER, description)


def _bool(description: str = "") -> dict[str, Any]:
    return _basic(OpenApiTypes.BOOL, description)


def _any(description: str = "") -> dict[str, Any]:
    return _basic(OpenApiTypes.ANY, description)


def _obj(properties: dict[str, Any], description: str = "") -> dict[str, Any]:
    return dict(build_object_type(properties=properties, description=description or None))


def _arr(items: dict[str, Any], description: str = "") -> dict[str, Any]:
    schema: dict[str, Any] = dict(build_array_type(items))
    if description:
        schema["description"] = description
    return schema


def _pk_name_schema() -> dict[str, Any]:
    """{pk, name} 对象引用（部门/父节点等）。"""
    return _obj({"pk": _str("主键"), "name": _str("名称")}, "{pk, name} 对象引用")


def _menu_ref_schema() -> dict[str, Any]:
    """菜单引用：{pk, title}。"""
    return _obj({"pk": _str("菜单主键"), "title": _str("菜单标题", nullable=True)}, "菜单引用")


def _role_ref_schema(with_active: bool = False) -> dict[str, Any]:
    """角色引用：{pk, name, code}；with_active=True 时附带 is_active。"""
    properties: dict[str, Any] = {"pk": _str("角色主键"), "name": _str("角色名"), "code": _str("角色编码")}
    if with_active:
        properties["is_active"] = _bool("是否启用")
    return _obj(properties, "角色引用")


def _preview_user_props(with_dept: bool) -> dict[str, Any]:
    """成员采样项属性；角色/岗位预览附带可空部门，部门预览仅直属成员基础字段。"""
    properties: dict[str, Any] = {
        "pk": _str("用户主键"),
        "username": _str("用户名"),
        "nickname": _str("昵称"),
        "is_active": _bool("是否启用"),
    }
    if with_dept:
        properties["dept"] = _nullable(_pk_name_schema(), "所属部门，未绑定部门时为 null")
    return properties


def _users_section_schema(user_schema: dict[str, Any]) -> dict[str, Any]:
    """持有用户采样段：total/truncated/sample_limit/list。"""
    return _obj(
        {
            "total": _int("可见成员总数"),
            "truncated": _bool("采样是否被截断"),
            "sample_limit": _int("采样上限"),
            "list": _arr(user_schema, "成员样本列表"),
        },
        "持有用户采样",
    )


def _menu_tree_node_schema() -> dict[str, Any]:
    """页面菜单树节点（children 递归同结构，仅存在子节点时出现）。"""
    return _obj(
        {
            "pk": _str("菜单主键"),
            "name": _str("组件名或权限码"),
            "rank": _int("排序号"),
            "path": _str("路由路径或 API 路径"),
            "menu_type": _int("菜单类型：0 目录 / 1 菜单 / 2 权限点"),
            "parent": _nullable(_pk_name_schema(), "父节点引用，根节点为 null"),
            "title": _str("菜单标题（无 meta 标题时回退 name）", nullable=True),
            "children": _arr(
                build_basic_type(OpenApiTypes.OBJECT) or {},
                "子节点列表（同节点结构，递归；仅存在子节点时出现）",
            ),
            "count": _int("直接子节点数（仅存在子节点时出现）"),
        },
        "页面菜单树节点",
    )


def _decoded_rule_schema() -> dict[str, Any]:
    """解码后的单条数据权限规则。"""
    return _obj(
        {
            "table": _str("规则表标识（模型 label_lower，* 表示全部表）", nullable=True),
            "table_label": _str("表中文名（未注册回退原值）"),
            "field": _str("规则字段名（* 表示全部字段）", nullable=True),
            "field_label": _str("字段中文名（未注册回退原值）"),
            "type": _str("规则类型码（如 value.user.id）", nullable=True),
            "type_text": _str("规则类型中文文案"),
            "match": _str("匹配符（缺省 exact）"),
            "match_text": _str("匹配符中文文案"),
            "value": _any("规则原始值（任意 JSON：字符串/数组/对象/数字/布尔/null）"),
            "value_text": _str("规则值解码后的可读文案"),
            "exclude": _bool("是否排除（取反）"),
        },
        "解码后的数据权限规则",
    )


def _decoded_grant_schema() -> dict[str, Any]:
    """解码后的数据权限授权组。"""
    return _obj(
        {
            "pk": _str("数据权限主键"),
            "name": _str("数据权限名称"),
            "is_active": _bool("是否启用"),
            "mode_type": _int("规则组合模式：0 或模式 / 1 且模式"),
            "menus": _arr(_menu_ref_schema(), "绑定菜单列表"),
            "menu_scoped": _bool("是否绑定菜单（仅对应菜单上下文生效）"),
            "rules": _arr(_decoded_rule_schema(), "解码后的规则列表"),
            "rule_text": _str("模式与规则的总述文案"),
        },
        "解码后的数据权限授权组",
    )


def _field_group_props() -> dict[str, Any]:
    """字段模型分组属性（model/model_label/fields/field_labels/readonly_fields）。"""
    return {
        "model": _str("模型标识（app_label.model_name）"),
        "model_label": _str("模型中文名"),
        "fields": _arr(_str(), "字段权限可见白名单（字段名）"),
        "field_labels": _arr(_str(), "与 fields 同序的字段中文名"),
        "readonly_fields": _arr(_str(), "只读字段名列表（fields 的子集，顺序跟随 fields）"),
    }


def _field_group_schema() -> dict[str, Any]:
    return _obj(_field_group_props(), "按模型分组的字段权限")


def _field_permission_group_schema(with_role: bool) -> dict[str, Any]:
    """字段权限分组（部门/角色预览的 field_permissions[] 项）。"""
    properties: dict[str, Any] = {"menu": _menu_ref_schema()}
    if with_role:
        properties["role"] = _role_ref_schema()
    properties["models"] = _arr(_field_group_schema(), "按模型分组的字段权限")
    return _obj(properties, "字段权限分组")


def _user_field_permission_row_schema() -> dict[str, Any]:
    """用户预览字段权限矩阵行（菜单 × 角色 × 模型，含 readonly_fields）。"""
    return _obj(
        {
            "menu": _menu_ref_schema(),
            "role": _role_ref_schema(),
            **_field_group_props(),
        },
        "用户字段权限矩阵行",
    )


def _api_permission_schema() -> dict[str, Any]:
    """可见 API 权限码项。"""
    return _obj(
        {
            "menu_pk": _str("权限点菜单主键"),
            "code": _str("权限码（动作:组件名）"),
            "method": _str("HTTP 方法（权限点可为 null）", nullable=True),
            "path": _str("接口路径（匹配用正则）"),
            "title": _str("权限点标题", nullable=True),
        },
        "API 权限码",
    )


def _trial_candidate_schema() -> dict[str, Any]:
    """数据权限试算候选模型。"""
    return _obj(
        {
            "label": _str("候选模型名称"),
            "display": _str("展示文案：中文名 (模型标识)"),
            "has_rules": _bool("是否存在启用授权规则命中该表"),
        },
        "数据权限试算候选模型",
    )


def _user_data_permissions_schema() -> dict[str, Any]:
    """用户数据权限明细：个人 + 部门祖先链 + 角色维度分组。"""
    return _obj(
        {
            "enabled": _bool("数据权限总开关"),
            "superuser_bypass": _bool("目标用户是否超管旁路"),
            "has_any_grant": _bool("是否存在通用生效的数据授权"),
            "personal": _arr(_decoded_grant_schema(), "个人绑定的启用数据权限"),
            "dept_chain": _arr(
                _obj(
                    {
                        "dept": _pk_name_schema(),
                        "relation": _str("与用户关系：self 本部门 / ancestor 上级部门"),
                        "is_active": _bool("部门是否启用"),
                        "effective": _bool("该层部门授权是否生效"),
                        "permissions": _arr(_decoded_grant_schema(), "该层部门绑定的启用数据权限"),
                    },
                    "部门祖先链分组",
                ),
                "部门祖先链逐层分组（自身→上级）",
            ),
            "role_grants": _arr(
                _obj(
                    {
                        "role": _role_ref_schema(),
                        "effective": _bool("角色及来源部门是否启用生效"),
                        "permissions": _arr(_decoded_grant_schema(), "角色绑定的启用数据权限"),
                    },
                    "角色维度数据权限分组",
                ),
                "角色维度数据权限分组列表（仅含存在绑定授权的角色）",
            ),
            "semantic_note": _str("数据权限语义说明"),
        },
        "用户数据权限明细",
    )


def _user_data_schema() -> dict[str, Any]:
    """用户权限预览 data 载荷。"""
    return _obj(
        {
            "user": _obj(
                {
                    "pk": _str("用户主键"),
                    "username": _str("用户名"),
                    "nickname": _str("昵称"),
                    "is_active": _bool("是否启用"),
                    "is_superuser": _bool("是否超级管理员"),
                    "dept": _nullable(_pk_name_schema(), "所属部门，未绑定部门时为 null"),
                    "roles": _arr(_role_ref_schema(with_active=True), "直挂角色列表"),
                },
                "目标用户信息",
            ),
            "menu_tree": _arr(_menu_tree_node_schema(), "可见页面菜单树（目录/菜单）"),
            "api_permissions": _arr(_api_permission_schema(), "可见 API 权限码列表"),
            "data_permissions": _user_data_permissions_schema(),
            "field_permissions": _arr(_user_field_permission_row_schema(), "字段权限矩阵"),
            "field_permission_enabled": _bool("字段权限总开关"),
            "trial_candidates": _arr(_trial_candidate_schema(), "数据权限试算候选模型"),
            "summary": _obj(
                {
                    "menu_count": _int("菜单树节点总数（含各层子节点）"),
                    "api_code_count": _int("API 权限码数量"),
                    "data_permission_count": _int("生效数据权限组数量（个人 + 部门链 + 角色）"),
                    "field_permission_count": _int("字段权限矩阵行数"),
                },
                "预览摘要计数",
            ),
        },
        "用户权限预览载荷",
    )


def _dept_data_schema() -> dict[str, Any]:
    """部门授权预览 data 载荷。"""
    return _obj(
        {
            "dept": _obj(
                {
                    "pk": _str("部门主键"),
                    "name": _str("部门名称"),
                    "code": _str("部门编码"),
                    "is_active": _bool("是否启用"),
                    "rank": _int("排序号"),
                    "parent": _nullable(_pk_name_schema(), "上级部门，无上级时为 null"),
                    "leader": _nullable(
                        _obj({"pk": _str("用户主键"), "username": _str("用户名"), "nickname": _str("昵称")}),
                        "部门主管，未指定时为 null",
                    ),
                    "child_count": _int("直属子部门数量"),
                    "active_child_count": _int("启用的直属子部门数量"),
                },
                "部门信息",
            ),
            "roles": _arr(_role_ref_schema(with_active=True), "部门挂载角色列表"),
            "menu_tree": _arr(_menu_tree_node_schema(), "部门挂载角色可见的页面菜单树"),
            "data_permissions": _obj(
                {
                    "enabled": _bool("数据权限总开关"),
                    "has_any_grant": _bool("是否存在部门绑定的启用数据权限"),
                    "rules": _arr(_decoded_grant_schema(), "部门绑定的启用数据权限（主语为部门成员）"),
                },
                "部门维度数据权限",
            ),
            "field_permissions": _arr(_field_permission_group_schema(with_role=True), "部门挂载角色的字段权限分组"),
            "field_permission_enabled": _bool("字段权限总开关"),
            "users": _users_section_schema(_obj(_preview_user_props(False), "部门直属成员样本")),
            "notes": _arr(_str(), "固定说明文案"),
        },
        "部门授权预览载荷",
    )


def _role_data_schema() -> dict[str, Any]:
    """角色授权预览 data 载荷。"""
    return _obj(
        {
            "role": _role_ref_schema(with_active=True),
            "menu_tree": _arr(_menu_tree_node_schema(), "角色授权菜单树"),
            "data_permissions": _arr(_decoded_grant_schema(), "角色绑定的启用数据权限（主语为角色成员）"),
            "field_permissions": _arr(_field_permission_group_schema(with_role=False), "角色的字段权限分组"),
            "users": _users_section_schema(_obj(_preview_user_props(True), "持有该角色的用户样本")),
        },
        "角色授权预览载荷",
    )


def _post_data_schema() -> dict[str, Any]:
    """岗位预览 data 载荷。"""
    return _obj(
        {
            "post": _obj(
                {
                    "pk": _str("岗位主键"),
                    "name": _str("岗位名称"),
                    "code": _str("岗位编码"),
                    "rank": _int("排序号"),
                    "is_active": _bool("是否启用"),
                    "description": _str("岗位描述，缺省为空字符串"),
                    "dept": _nullable(_pk_name_schema(), "所属部门，未绑定部门时为 null"),
                },
                "岗位信息",
            ),
            "users": _users_section_schema(_obj(_preview_user_props(True), "持有该岗位的用户样本")),
            "notes": _arr(_str(), "固定说明文案"),
        },
        "岗位预览载荷",
    )


def _trial_menu_schema() -> dict[str, Any]:
    """试算 menu 字段：数据试算为菜单 pk 字符串（可空），字段试算为 {pk, title} 对象。"""
    return {
        "description": "菜单上下文：scope=data 时为可见页面菜单主键（可为 null）；scope=field 时为 {pk, title} 对象",
        "oneOf": [
            _nullable(_str(), "scope=data 时的菜单主键，通用上下文为 null"),
            _menu_ref_schema(),
        ],
    }


def _trial_grant_diagnosis_schema() -> dict[str, Any]:
    """试算授权诊断项。"""
    return _obj(
        {
            "source": _str("授权来源：dept / personal / draft"),
            "name": _str("授权组名称"),
            "dept_name": _str("来源部门名（仅 source=dept）", nullable=True),
            "applied": _bool("规则是否编译成功并参与诊断"),
            "selected": _bool("是否进入本次合并集合"),
            "kind": _str("判定结果：all / condition / deny / none"),
        },
        "授权诊断项",
    )


def _trial_data_scope_props() -> dict[str, Any]:
    """scope=data 返回的属性集合。"""
    return {
        "model": _str("试算模型标识（app_label.model_name，scope=data）"),
        "scope_mode": _str("实际走的菜单范围：generic / list / exact（scope=data）"),
        "count": _int("命中行数（scope=data）"),
        "sql": _str("最终过滤 SQL 文本（scope=data，SQL 不执行）"),
        "sample": _arr(
            _obj({"pk": _str("样本行主键"), "label": _str("样本行标识 str(obj)")}, "样本行"),
            "样本行列表（scope=data）",
        ),
        "sample_limit": _int("样本行展示上限（scope=data）"),
        "grants": _arr(_trial_grant_diagnosis_schema(), "授权诊断列表（scope=data）"),
        "elapsed_ms": _number("试算耗时毫秒（scope=data）"),
        "is_superuser": _bool("目标用户是否超级管理员（scope=data）"),
        "data_enabled": _bool("数据权限总开关（scope=data）"),
    }


def _trial_field_scope_props() -> dict[str, Any]:
    """scope=field 返回的属性集合。"""
    return {
        "enabled": _bool("字段权限总开关（scope=field）"),
        "superuser_bypass": _bool("目标用户是否超管旁路（scope=field）"),
        "models": _arr(
            _obj(
                {
                    "model": _str("模型标识"),
                    "model_label": _str("模型中文名"),
                    "configured": _bool("该菜单下是否已配置白名单"),
                    "fields": _arr(_str(), "生效可见字段名列表（注册表顺序 + 注册表外历史字段）"),
                    "field_labels": _arr(_str(), "与 fields 同序的字段中文名"),
                    "readonly_fields": _arr(
                        _str(), "只读字段名列表（fields 的子集，顺序跟随 fields；draft 新增字段不产生只读）"
                    ),
                    "draft_fields": _arr(_str(), "草稿带来的字段列表"),
                    "total_fields": _int("注册表字段总数"),
                    "total_field_labels": _arr(_str(), "注册表字段中文名列表"),
                },
                "字段权限试算模型分组",
            ),
            "字段矩阵（scope=field）",
        ),
    }


def user_preview_schema() -> Any:
    """用户权限预览（GET /api/identity/user/{id}/preview）响应 schema。"""
    return get_default_response_schema({"data": _user_data_schema()})


def dept_preview_schema() -> Any:
    """部门授权预览（GET /api/identity/dept/{id}/preview）响应 schema。"""
    return get_default_response_schema({"data": _dept_data_schema()})


def role_preview_schema() -> Any:
    """角色授权预览（GET /api/identity/role/{id}/preview）响应 schema。"""
    return get_default_response_schema({"data": _role_data_schema()})


def post_preview_schema() -> Any:
    """岗位预览（GET /api/identity/posts/{id}/preview）响应 schema。"""
    return get_default_response_schema({"data": _post_data_schema()})


def preview_trial_schema() -> Any:
    """权限试算（POST /api/identity/user/{id}/preview/trial）响应 schema。

    scope=data 与 scope=field 返回键集合不同，此处声明两者并集；所有属性均非必填，
    消费方按 scope 判别实际形状。
    """
    properties = {
        "scope": _str("试算作用域：data（数据权限，默认）或 field（字段权限）"),
        "menu": _trial_menu_schema(),
        "draft_applied": _bool("本次试算是否应用了草稿（两作用域通用）"),
        "note": _str("补充说明（超管/总开关关闭/草稿/未配置裁空等提示），无则为 null", nullable=True),
        **_trial_data_scope_props(),
        **_trial_field_scope_props(),
    }
    return get_default_response_schema(
        {
            "data": _obj(
                properties,
                "试算结果：scope=data 返回 model/scope_mode/count/sql/sample/sample_limit/grants/"
                "elapsed_ms/is_superuser/data_enabled；scope=field 返回 enabled/superuser_bypass/models；"
                "scope/menu/draft_applied/note 两作用域共有；所有属性均可缺省",
            )
        }
    )
