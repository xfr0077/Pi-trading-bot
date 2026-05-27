#!/bin/bash
# ============================================================
# VPS 部署更新脚本 — 切换到 OBI 策略
# ============================================================
# 运行方式: bash deploy-scripts/update-vps.sh
# 前提: VPS 上已有 trading-bot 项目, docker-compose 已安装
# ============================================================

set -e

echo "╔═══════════════════════════════════════════════════╗"
echo "║   OBI 策略部署更新                               ║"
echo "╚═══════════════════════════════════════════════════╝"
echo ""

# 1. 从 GitHub 拉取最新代码（或本地 scp）
if [ -d "/root/trading-bot/.git" ]; then
    echo "📥 拉取最新代码..."
    cd /root/trading-bot
    git pull origin master
else
    echo "📥 首次部署请先将项目复制到 VPS"
    echo "   scp -r trading-bot root@<VPS_IP>:/root/"
    exit 1
fi

# 2. 备份旧的 docker-compose
echo "📦 备份旧配置..."
cp /root/trading-bot/configs/docker-compose.yml /root/trading-bot/configs/docker-compose.yml.bak

# 3. 重建并重启 OBI 服务
echo "🔧 重建 OBI runner 镜像..."
cd /root/trading-bot
docker compose -f configs/docker-compose.yml build obi-runner

echo "🔄 重启所有服务..."
docker compose -f configs/docker-compose.yml down
docker compose -f configs/docker-compose.yml up -d

# 4. 检查服务状态
echo "⏳ 等待服务启动..."
sleep 10

echo ""
echo "📊 服务状态:"
docker compose -f configs/docker-compose.yml ps

echo ""
echo "📋 OBI runner 日志:"
docker compose -f configs/docker-compose.yml logs --tail=20 obi-runner

echo ""
echo "✅ 部署完成！"
echo ""
echo "检查 TS Engine flip 逻辑是否运行:"
echo "  docker compose -f configs/docker-compose.yml logs ts-engine | grep -i flip"
echo ""
echo "手动检查 OBI 信号:"
echo "  docker compose -f configs/docker-compose.yml logs obi-runner"
