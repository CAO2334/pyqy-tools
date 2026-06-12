import urllib.request
import socket
import psutil
import time
from collections import defaultdict, Counter

# ================= 探测配置 =================
TIMEOUT = 2.0
CHECK_INTERVAL = 1.5

# 拨测目标配置
TARGETS = {
    "DNS": "www.aliyun.com",                 # 用于测试域名解析
    "TCP": ("223.5.5.5", 53),                # 阿里DNS的TCP端口，用于测试无特征纯TCP
    "HTTP": "http://www.qq.com",             # 明文 HTTP
    "HTTPS": "https://www.baidu.com"         # 加密 HTTPS (最易触发卡巴斯基死锁)
}
# ============================================

def take_tcp_snapshot(failed_protocol):
    """抓取全网 TCP 连接快照"""
    print(f"\n[!] 检测到 【{failed_protocol}】 协议阻塞，正在抓取底层快照...")
    
    try:
        connections = psutil.net_connections(kind='tcp')
    except psutil.AccessDenied:
        print("错误：请以管理员权限运行！")
        return

    process_stats = defaultdict(Counter)
    total_state_counts = Counter()
    
    for conn in connections:
        state = conn.status
        pid = conn.pid if conn.pid else 0
        total_state_counts[state] += 1
        process_stats[pid][state] += 1

    print("-" * 65)
    print(f"【全局 TCP 状态统计】(崩溃点: {failed_protocol})")
    for state, count in total_state_counts.items():
        if state in ['TIME_WAIT', 'SYN_SENT', 'CLOSE_WAIT'] and count > 80:
            print(f"  -> {state.ljust(12)}: {count} 个 (⚠️ 严重异常堆积)")
        else:
            print(f"  -> {state.ljust(12)}: {count} 个")
            
    print("\n【异常进程排查 (Top 3 嫌疑进程)】")
    sorted_pids = sorted(process_stats.keys(), key=lambda p: sum(process_stats[p].values()), reverse=True)[:3]
    
    for pid in sorted_pids:
        stats = process_stats[pid]
        total_conns = sum(stats.values())
        
        if pid == 0:
            p_name = "System/Kernel (系统内核)"
        else:
            try:
                p_name = psutil.Process(pid).name()
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                p_name = "Unknown"
                
        print(f"  [PID: {str(pid).ljust(5)}] {p_name.ljust(20)} | 占用连接: {total_conns}")
        state_str = ", ".join([f"{k}: {v}" for k, v in stats.items()])
        print(f"      -> 状态: {state_str}")
    print("-" * 65)


def test_dns():
    try:
        socket.gethostbyname(TARGETS["DNS"])
        return True, ""
    except Exception as e:
        return False, str(e)

def test_tcp():
    try:
        s = socket.create_connection(TARGETS["TCP"], timeout=TIMEOUT)
        s.close()
        return True, ""
    except Exception as e:
        return False, str(e)

def test_http(url):
    try:
        req = urllib.request.Request(url, method="HEAD")
        urllib.request.urlopen(req, timeout=TIMEOUT)
        return True, ""
    except Exception as e:
        return False, str(e)

def start_multi_probe():
    print("开始全协议多维拨测... (按 Ctrl+C 停止)\n")
    success_count = 0
    
    while True:
        results = {
            "DNS": test_dns(),
            "纯TCP": test_tcp(),
            "HTTP": test_http(TARGETS["HTTP"]),
            "HTTPS": test_http(TARGETS["HTTPS"])
        }
        
        # 检查是否有失败的协议
        failed_protocols = [proto for proto, (status, msg) in results.items() if not status]
        
        if failed_protocols:
            failed_str = ", ".join(failed_protocols)
            print(f"\n[{time.strftime('%H:%M:%S')}] 🚨 拨测失败！中断协议: {failed_str}")
            
            # 打印具体错误原因
            for proto in failed_protocols:
                _, err_msg = results[proto]
                print(f"    - {proto} 错误: {err_msg}")
                
            # 触发快照
            take_tcp_snapshot(failed_str)
            print("\n等待 5 秒后恢复探测...\n")
            time.sleep(5)
            success_count = 0
        else:
            success_count += 1
            if success_count % 3 == 0:
                print(f"[{time.strftime('%H:%M:%S')}] 心跳正常 (DNS/TCP/HTTP/HTTPS 全部连通 | 已连续 {success_count} 次)")
                
        time.sleep(CHECK_INTERVAL)

if __name__ == "__main__":
    # 为了避免应用层请求被某些代理缓存，禁用全局代理环境变量
    import os
    os.environ['http_proxy'] = ''
    os.environ['https_proxy'] = ''
    
    start_multi_probe()