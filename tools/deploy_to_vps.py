#!/usr/bin/env python3
"""
一键部署到 VPS

1. SSH 连接 VPS
2. 复制更新后的策略文件
3. 配置 147U 仓位限制
4. 重启服务
"""

import paramiko
import os
import time

VPS = {
    'hostname': '43.247.132.103',
    'port': 22,
    'username': 'root',
    'password': '1TvHidSDi4eKJSoi',
}

REMOTE_DIR = '/opt/trading-system'
LOCAL_STRATEGIES = r'C:\Users\Administrator\trading-bot\src\python-ai\src\strategies'
LOCAL_ORDERBOOK = r'C:\Users\Administrator\trading-bot\src\python-ai\src\lighter_orderbook.py'
LOCAL_OBI = r'C:\Users\Administrator\trading-bot\src\python-ai\src\strategies\orderbook_imbalance.py'


def ssh_exec(ssh, cmd, timeout=30):
    """SSH 执行命令并返回输出"""
    stdin, stdout, stderr = ssh.exec_command(cmd, timeout=timeout)
    exit_code = stdout.channel.recv_exit_status()
    out = stdout.read().decode().strip()
    err = stderr.read().decode().strip()
    return out, err, exit_code


def scp_file(ssh, local_path, remote_path):
    """通过 SFTP 上传文件"""
    sftp = ssh.open_sftp()
    sftp.put(local_path, remote_path)
    sftp.close()
    print(f'  📄 {os.path.basename(local_path)}')


def main():
    print(f'\n{"="*50}')
    print(f'  部署到 VPS {VPS["hostname"]}')
    print(f'  账户余额: 147 USDC')
    print(f'{ "="*50}\n')

    # SSH 连接
    ssh = paramiko.SSHClient()
    ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    ssh.connect(**VPS)
    print(f'✅ SSH 连接成功\n')

    # 1. 停服务
    print('⏹️  停止服务...')
    ssh_exec(ssh, f'cd {REMOTE_DIR} && docker compose stop ts-engine python-ai')
    time.sleep(2)
    print('✅ 已停止\n')

    # 2. 上传策略文件
    print('📤 上传策略文件...')
    
    # orderbook_imbalance.py
    scp_file(ssh, LOCAL_OBI, f'{REMOTE_DIR}/python-ai/src/strategies/orderbook_imbalance.py')
    
    # __init__.py (更新注册)
    local_init = os.path.join(LOCAL_STRATEGIES, '__init__.py')
    scp_file(ssh, local_init, f'{REMOTE_DIR}/python-ai/src/strategies/__init__.py')
    
    # lighter_orderbook.py
    scp_file(ssh, LOCAL_ORDERBOOK, f'{REMOTE_DIR}/python-ai/src/lighter_orderbook.py')

    print('✅ 文件上传完成\n')

    # 3. 配置 147U 风控
    print('🔒 配置风控 (147U 账户)...')
    
    # 读取当前的 config.py 并修改仓位限制
    out, _, _ = ssh_exec(ssh, f'cat {REMOTE_DIR}/python-ai/src/config.py')
    
    # 检查 ENV 文件，设置仓位上限
    env_config = """
# 147U 账户风控 - 自动部署
MAX_POSITION_SIZE=0.01
MAX_DAILY_LOSS=5
MAX_CONCURRENT_SIGNALS=1
MIN_CONFIDENCE=60
SIGNAL_TTL_MS=300000
"""
    ssh_exec(ssh, f'cat > {REMOTE_DIR}/.env << \'ENVEOF\'\n'
             f'DEX_PROVIDER=lighter\n'
             f'DEX_ENV=mainnet\n'
             f'LIGHTER_API_KEY_INDEX=7\n'
             f'LIGHTER_API_PRIVATE_KEY=717501be92f2c0f5ddf2f5b3a9d8962c1170119822aebc0d8f25b798d61ab068b7d9682eb30e885d\n'
             f'LIGHTER_BASE_URL=https://mainnet.zklighter.elliot.ai\n'
             f'LIGHTER_ACCOUNT_INDEX=725539\n'
             f'WALLET_ADDRESS=0xF380e481B121E0d5fC0D06d7370f6CFC81A195F5\n'
             f'SYMBOLS=ETH_USDT_Perp\n'
             f'GRPC_PORT=50051\n'
             f'SQLITE_PATH=/data/trades.db\n'
             f'MAX_POSITION_SIZE=0.01\n'
             f'MAX_DAILY_LOSS=5\n'
             f'MAX_CONCURRENT_SIGNALS=1\n'
             f'MIN_CONFIDENCE=60\n'
             f'ENVEOF\n')
    print('✅ 风控已配置\n')

    # 4. 重启服务
    print('🚀 重启服务...')
    out, err, code = ssh_exec(ssh, f'cd {REMOTE_DIR} && docker compose up -d ts-engine python-ai 2>&1')
    print(out[:500])
    time.sleep(5)

    # 5. 检查状态
    print('\n📊 服务状态:')
    out, _, _ = ssh_exec(ssh, 'docker ps --format "table {{.Names}}\t{{.Status}}"')
    print(out)
    
    print('\n📋 TS Engine 日志 (最近 10 行):')
    out, _, _ = ssh_exec(ssh, 'docker logs trading-system-ts-engine-1 --tail 10 2>&1')
    print(out[:500])

    ssh.close()
    print(f'\n{"="*50}')
    print(f'  ✅ 部署完成!')
    print(f'  策略: SMA Crossover + OBI')
    print(f'  仓位上限: 0.01 ETH/BTC')
    print(f'  每日亏损上限: $5')
    print(f'  VPS: {VPS["hostname"]}')
    print(f'{"="*50}')


if __name__ == '__main__':
    main()
