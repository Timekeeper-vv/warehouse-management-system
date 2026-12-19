#!/usr/bin/env bash
#
# WMS 仓库管理系统 —— 一键启停脚本
#
# 用法：
#   ./start.sh              启动全部服务（快，跳过数据库迁移与静态收集）
#   ./start.sh --full       启动前执行 migrate + collectstatic（首次部署/改了模型时用）
#   ./start.sh stop         停止 Django 与 MinIO（不动系统级 MySQL/Redis）
#   ./start.sh status       查看四个服务的运行状态
#
# 说明：
#   MySQL / Redis 由 Homebrew 托管，脚本只负责检查与提示，不会擅自重启系统服务。
#   MinIO / Django 由本脚本以日志方式后台拉起，日志位于 logs/ 目录。

set -uo pipefail

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BACKEND="$PROJECT_ROOT/backend"
VENV_PY="$BACKEND/.venv/bin/python"
LOG_DIR="$PROJECT_ROOT/logs"
MINIO_BIN="/opt/homebrew/bin/minio"
MINIO_DATA="/Users/mac/.minio"

MINIO_ROOT_USER="${MINIO_ROOT_USER:-minioadmin}"
MINIO_ROOT_PASSWORD="${MINIO_ROOT_PASSWORD:-minioadmin}"

C_OK=$'\033[32m'; C_ERR=$'\033[31m'; C_WARN=$'\033[33m'; C_DIM=$'\033[2m'; C_RST=$'\033[0m'

mkdir -p "$LOG_DIR"

port_up() { lsof -ti "tcp:$1" >/dev/null 2>&1; }

say()  { printf "%s\n" "$*"; }
ok()   { printf "  ${C_OK}✔${C_RST} %s\n" "$*"; }
bad()  { printf "  ${C_ERR}✘${C_RST} %s\n" "$*"; }
warn() { printf "  ${C_WARN}!${C_RST} %s\n" "$*"; }
dim()  { printf "  ${C_DIM}%s${C_RST}\n" "$*"; }

# ---------------------------------------------------------------------------
# 状态
# ---------------------------------------------------------------------------
cmd_status() {
  say ""
  say "WMS 服务状态"
  say "────────────────────────────────────────────"
  local label port
  for spec in "MySQL:3306" "Redis:6379" "MinIO:9000" "Django:8000"; do
    label="${spec%%:*}"; port="${spec##*:}"
    if port_up "$port"; then
      ok "$(printf '%-8s :%s  运行中 (PID %s)' "$label" "$port" "$(lsof -ti tcp:$port | head -1)")"
    else
      bad "$(printf '%-8s :%s  未启动' "$label" "$port")"
    fi
  done
  say "────────────────────────────────────────────"
  if port_up 9001; then dim "MinIO 控制台：http://localhost:9001"; fi
  if port_up 8000; then dim "系统入口：    http://localhost:8000"; fi
  say ""
}

# ---------------------------------------------------------------------------
# MySQL / Redis（Homebrew 托管，只检查 + 尝试拉起）
# ---------------------------------------------------------------------------
ensure_mysql() {
  if port_up 3306; then ok "MySQL :3306 已就绪"; return 0; fi
  warn "MySQL :3306 未运行，尝试通过 Homebrew 启动…"
  brew services start mysql >/dev/null 2>&1 || brew services start mysql@8.0 >/dev/null 2>&1 || true
  for _ in $(seq 1 20); do
    port_up 3306 && { ok "MySQL 已启动"; return 0; }
    sleep 1
  done
  bad "MySQL 启动失败，请手动执行：brew services start mysql"
  return 1
}

ensure_redis() {
  if port_up 6379; then ok "Redis :6379 已就绪"; return 0; fi
  warn "Redis :6379 未运行，尝试启动…"
  if command -v redis-server >/dev/null 2>&1; then
    redis-server --daemonize yes --port 6379 >/dev/null 2>&1 || true
  else
    brew services start redis >/dev/null 2>&1 || true
  fi
  for _ in $(seq 1 10); do
    port_up 6379 && { ok "Redis 已启动"; return 0; }
    sleep 1
  done
  bad "Redis 启动失败，请手动执行：redis-server --daemonize yes"
  return 1
}

# ---------------------------------------------------------------------------
# MinIO
# ---------------------------------------------------------------------------
ensure_minio() {
  if port_up 9000; then ok "MinIO :9000 已就绪"; return 0; fi
  if [ ! -x "$MINIO_BIN" ]; then
    bad "未找到 MinIO 可执行文件：$MINIO_BIN"
    return 1
  fi
  warn "MinIO :9000 未运行，正在后台启动…"
  MINIO_ROOT_USER="$MINIO_ROOT_USER" MINIO_ROOT_PASSWORD="$MINIO_ROOT_PASSWORD" \
    nohup "$MINIO_BIN" server "$MINIO_DATA" --console-address :9001 \
    >"$LOG_DIR/minio.log" 2>&1 &
  for _ in $(seq 1 15); do
    port_up 9000 && { ok "MinIO 已启动（控制台 :9001）"; return 0; }
    sleep 1
  done
  bad "MinIO 启动失败，查看日志：$LOG_DIR/minio.log"
  return 1
}

# ---------------------------------------------------------------------------
# Django
# ---------------------------------------------------------------------------
ensure_django() {
  if port_up 8000; then ok "Django :8000 已就绪"; return 0; fi
  if [ ! -x "$VENV_PY" ]; then
    bad "未找到虚拟环境解释器：$VENV_PY"
    return 1
  fi
  if [ "${1:-}" = "--full" ]; then
    say ""
    say "执行数据库迁移与静态文件收集…"
    ( cd "$BACKEND" && "$VENV_PY" manage.py migrate --noinput >"$LOG_DIR/migrate.log" 2>&1 ) \
      && ok "migrate 完成" || { bad "migrate 失败，见 $LOG_DIR/migrate.log"; return 1; }
    ( cd "$BACKEND" && "$VENV_PY" manage.py collectstatic --noinput >"$LOG_DIR/collectstatic.log" 2>&1 ) \
      && ok "collectstatic 完成" || warn "collectstatic 有告警，见 $LOG_DIR/collectstatic.log"
  fi
  warn "Django :8000 未运行，正在后台启动…"
  ( cd "$BACKEND" && nohup "$VENV_PY" manage.py runserver 0.0.0.0:8000 --noreload \
      >"$LOG_DIR/django.log" 2>&1 & )
  for _ in $(seq 1 20); do
    port_up 8000 && { ok "Django 已启动"; return 0; }
    sleep 1
  done
  bad "Django 启动失败，查看日志：$LOG_DIR/django.log"
  tail -n 20 "$LOG_DIR/django.log" 2>/dev/null
  return 1
}

# ---------------------------------------------------------------------------
# 停止
# ---------------------------------------------------------------------------
cmd_stop() {
  say ""
  say "停止 WMS 应用进程（不动系统级 MySQL / Redis）"
  local port label pid
  for spec in "Django:8000" "MinIO:9000"; do
    label="${spec%%:*}"; port="${spec##*:}"
    pid="$(lsof -ti tcp:$port 2>/dev/null | head -1)"
    if [ -n "$pid" ]; then
      kill "$pid" 2>/dev/null && ok "$label (PID $pid) 已停止" || bad "$label 停止失败"
    else
      dim "$label 本就未运行"
    fi
  done
  sleep 1
  say ""
}

# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------
cmd_start() {
  local full_flag="${1:-}"
  say ""
  say "WMS 仓库管理系统 启动中"
  say "════════════════════════════════════════════"
  local failed=0
  ensure_mysql   || failed=1
  ensure_redis   || failed=1
  ensure_minio   || failed=1
  ensure_django "$full_flag" || failed=1
  say "════════════════════════════════════════════"
  if [ "$failed" -eq 0 ]; then
    say "${C_OK}全部服务就绪${C_RST}"
    say ""
    say "  系统入口：  http://localhost:8000"
    say "  登录账号：  admin / wms#2025"
    say "  MinIO 控制台：http://localhost:9001  (minioadmin / minioadmin)"
    say "  日志目录：  $LOG_DIR"
  else
    say "${C_ERR}部分服务启动失败，请查看上方提示${C_RST}"
  fi
  say ""
  exit "$failed"
}

case "${1:-start}" in
  stop)   cmd_stop ;;
  status) cmd_status ;;
  --full) cmd_start --full ;;
  *)      cmd_start ;;
esac
