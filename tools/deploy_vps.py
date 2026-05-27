#!/usr/bin/env python3
"""一键部署到 VPS"""
import paramiko, os, time, base64

VPS = {'hostname': '43.247.132.103', 'port': 22, 'username': 'root', 'password': '1TvHidSDi4eKJSoi'}
BASE = '/opt/trading-system'

ssh = paramiko.SSHClient()
ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
ssh.connect(**VPS)

def run(cmd, timeout=30):
    _, stdout, stderr = ssh.exec_command(cmd, timeout=timeout)
    return stdout.read().decode().strip() + stderr.read().decode().strip()

def upload(local, remote):
    with open(local, 'rb') as f:
        b64 = base64.b64encode(f.read()).decode()
    run(f"echo '{b64}' | base64 -d > {remote}")
    print(f'  {os.path.basename(local)}')

base = r'C:\Users\Administrator\trading-bot\src\python-ai\src'

# 1. 创建目录
run(f'mkdir -p {BASE}/python-ai/src/strategies')

# 2. 上传策略文件
print('上传策略文件...')
for f in ['__init__.py', 'orderbook_imbalance.py']:
    upload(f'{base}/strategies/{f}', f'{BASE}/python-ai/src/strategies/{f}')

# 3. 上传 OBI 供应器
print('上传数据供应器...')
upload(f'{base}/lighter_orderbook.py', f'{BASE}/python-ai/src/lighter_orderbook.py')

# 4. 配置 .env
print('配置风控 (147U)...')
env = (
    'DEX_PROVIDER=lighter\n'
    'DEX_ENV=mainnet\n'
    'LIGHTER_API_KEY_INDEX=7\n'
    'LIGHTER_API_PRIVATE_KEY=717501be92f2c0f5ddf2f5b3a9d8962c1170119822aebc0d8f25b798d61ab068b7d9682eb30e885d\n'
    'LIGHTER_BASE_URL=https://mainnet.zklighter.elliot.ai\n'
    'LIGHTER_ACCOUNT_INDEX=725539\n'
    'WALLET_ADDRESS=0xF380e481B121E0d5fC0D06d7370f6CFC81A195F5\n'
    'SYMBOLS=ETH_USDT_Perp\n'
    'GRPC_PORT=50051\n'
    'MAX_POSITION_SIZE=0.01\n'
    'MAX_DAILY_LOSS=5\n'
    'MAX_CONCURRENT_SIGNALS=1\n'
    'MIN_CONFIDENCE=60\n'
)
import base64 as b64_module
env_b64 = base64.b64encode(env.encode()).decode()
run(f'echo "{env_b64}" | base64 -d > {BASE}/.env')

# 5. 重启
print('重启服务...')
print(run('cd /opt/trading-system && docker compose up -d ts-engine python-ai 2>&1'))
time.sleep(5)

# 6. 状态
print('\n服务状态:')
print(run('docker ps --format "table {{.Names}}\t{{.Status}}"'))

print('\nTS Engine 日志:')
print(run('docker logs trading-system-ts-engine-1 --tail 10 2>&1'))

ssh.close()
print('\n✅ 部署完成')
