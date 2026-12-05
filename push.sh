#!/usr/bin/env bash
# push.sh —— 一键提交并推送到两个仓库
#
# 用法：
#   bash push.sh                    # 提交说明自动用时间戳
#   bash push.sh "修复发牌顺序"      # 用你自己的说明
#   bash push.sh --dry-run          # 只看会提交什么，不真的提交/推送
#
# 注意：脚本会先 cd 到自己所在目录，所以在哪个目录执行都能正常工作。

set -euo pipefail

cd "$(dirname "$0")"

DRY_RUN=0
if [ "${1:-}" = "--dry-run" ] || [ "${1:-}" = "-n" ]; then
    DRY_RUN=1
    shift
fi

BRANCH="$(git rev-parse --abbrev-ref HEAD)"
MSG="${1:-更新 $(date '+%Y-%m-%d %H:%M')}"

# ---------- 1. 没有改动就退出 ----------
if [ -z "$(git status --porcelain)" ]; then
    echo "工作区干净，没有需要推送的改动。"
    exit 0
fi

# ---------- 2. 列出改动，让人扫一眼 ----------
echo "=== 将要提交的改动（分支 $BRANCH）==="
git status --short
echo

# ---------- 3. 大文件提醒 ----------
git ls-files -z --others --modified --exclude-standard |
while IFS= read -r -d '' f; do
    [ -f "$f" ] || continue
    MB=$(( $(wc -c < "$f") / 1048576 ))
    if [ "$MB" -ge 10 ]; then
        echo "警告：$f 有 ${MB} MB，GitHub 可能拒收（单文件上限 100MB）"
    fi
done

# ---------- 4. 提交 ----------
if [ "$DRY_RUN" -eq 1 ]; then
    echo "（dry-run）提交说明会是：$MSG"
    echo "（dry-run）到这一步就停下，没有提交也没有推送。"
    exit 0
fi

git add -A
git commit -m "$MSG"

# ---------- 5. 逐个远端推送 ----------
for remote in origin ustc; do
    if git remote get-url "$remote" >/dev/null 2>&1; then
        echo
        echo "-> 推送到 $remote ($(git remote get-url "$remote"))"
        git push "$remote" "$BRANCH"
    else
        echo
        echo "跳过 $remote（没有配置这个远端）"
    fi
done

echo
echo "完成：origin 和 ustc 都已更新"
