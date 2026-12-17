#!/bin/bash

# 框架内核与官方 app 为工作区成员：源码在 /data/xadmin-server/packages/xadmin-{common,demo,devtools,chat,dataset,ai,approval,auth-extras,open-platform}/，
# 运行期经 PYTHONPATH 引入（镜像 ENV 同口径）。放在 entrypoint 里可让
# bind mount 部署「重启容器即生效」，无需重建镜像。
export PYTHONPATH="/data/xadmin-server/packages/xadmin-common:/data/xadmin-server/packages/xadmin-demo:/data/xadmin-server/packages/xadmin-devtools:/data/xadmin-server/packages/xadmin-cli:/data/xadmin-server/packages/xadmin-chat:/data/xadmin-server/packages/xadmin-dataset:/data/xadmin-server/packages/xadmin-ai:/data/xadmin-server/packages/xadmin-approval:/data/xadmin-server/packages/xadmin-auth-extras:/data/xadmin-server/packages/xadmin-open-platform${PYTHONPATH:+:${PYTHONPATH}}"

function cleanup()
{
    local pids
    pids=$(jobs -p)
    if [[ "${pids}" != ""  ]]; then
        kill "${pids}" >/dev/null 2>/dev/null
    fi
}

action="${1-start}"
service="${2-all}"

trap cleanup EXIT

# 语言包：.mo 是 gitignore 项（不随仓库分发），缺失或落后于 .po 时按需编译（幂等）。
# 跳过该步骤会让界面文案回退英文；无写权限（bind mount 属主不符）时仅告警，不阻断启动。
ensure_locale() {
    local po mo
    for po in /data/xadmin-server/locale/*/LC_MESSAGES/django.po; do
        [ -f "${po}" ] || continue
        mo="${po%.po}.mo"
        if [ ! -f "${mo}" ] || [ "${po}" -nt "${mo}" ]; then
            # 临时文件 + mv 原子替换：web/task/beat 容器可能同时启动并编译同一 po
            if msgfmt -o "${mo}.tmp" "${po}" 2>/dev/null && mv -f "${mo}.tmp" "${mo}"; then
                echo "locale compiled: ${po}"
            else
                rm -f "${mo}.tmp"
                echo "WARN: locale compile failed (check directory write permission): ${po}"
            fi
        fi
    done
}

if [[ "$action" != "bash" && "$action" != "sh" ]]; then
    ensure_locale
fi

# 一次性迁移动作（`command: ["migrate"]`）：在独立容器里跑完迁移即退出。
# 用途：多副本/滚动发布前的显式迁移步骤（web 侧配 AUTO_MIGRATE=false 即不再自动迁移），
# 也用于发布窗口内的手工迁移。必须**先于**下面的 pid 清理返回：service 缺省是 all，
# 清理会删掉其它正在运行容器管理的 pid 文件（见下方注释）。
if [[ "$action" == "migrate" ]]; then
    exec python manage.py migrate --noinput
fi

if [[ "$action" != "bash" && "$action" != "sh" && "$action" != "sleep" ]]; then
    # 只清理当前容器管理的服务 pid：多 worker 容器共享同一 tmp 目录，
    # 全量 rm 会误删其他容器的 pid 文件，导致其 watcher 误判停止而重复拉起同名 worker
    case "$service" in
        all)
            rm -f /data/xadmin-server/tmp/*.pid
            ;;
        task)
            rm -f /data/xadmin-server/tmp/celery_default.pid /data/xadmin-server/tmp/celery_heavy.pid /data/xadmin-server/tmp/beat.pid
            ;;
        web)
            rm -f /data/xadmin-server/tmp/gunicorn.pid /data/xadmin-server/tmp/flower.pid
            ;;
        beat|celery_default|celery_heavy|flower|gunicorn)
            rm -f /data/xadmin-server/tmp/$service.pid
            ;;
    esac
fi

# exec：让真正的服务进程成为容器 PID 1，停止信号才能直达它。bash 不转发信号，
# 且内核不对 PID 1 施加信号的默认动作（未注册处理函数即丢弃），因此此前 docker stop
# 只能等 stop_grace_period 到点后 SIGKILL——空闲容器也要等满宽限期（实测 heavy 300s、
# worker 120s 才 Stopped）。优雅停止逻辑见 ServicesUtil 的停止信号处理。
if [[ "${action:0:1}" == "/" ]];then
    exec "$@"
elif [[ "$action" == "bash" || "$action" == "sh" ]];then
    bash
elif [[ "$action" == "sleep" ]];then
    echo "Sleep 365 days"
    exec sleep 365d
elif [[ "$action" == "start" ]];then
    # 服务启动：service 缺省 all（compose 侧 command 形如 `start web`）
    exec python manage.py "${action}" "${service}"
else
    # 其余管理命令：原样转发全部参数。不能补 service——`upgrade_check` 会被拼成
    # `upgrade_check all`，argparse 报 unrecognized arguments，手工运维命令
    # （upgrade_check / legacy_align / post_upgrade 等）只能靠 `--entrypoint bash -c` 绕行。
    exec python manage.py "$@"
fi

