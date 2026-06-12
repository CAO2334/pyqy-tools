import urllib.request
import urllib.error
import psutil
import time
from collections import defaultdict, Counter

# 测试配置
TEST_URL = "https://www.baidu.com"  # 使用 HTTPS 触发卡巴斯基/系统过滤层
TIMEOUT_SECONDS = 2                 # 超过2秒无响应视为网络阻塞
CHECK_INTERVAL = 1                  # 探测间隔（秒）

def take_tcp_snapshot():
    """抓取全网 TCP 连接快照，按进程和状态统计"""
    print("\n[!] 正在抓取系统底层 TCP 状态快照...")
    
    try:
        connections = psutil.net_connections(kind='tcp')
    except psutil.AccessDenied:
        print("错误：无法获取进程信息，请务必以【管理员权限】运行此脚本！")
        return

    # 统计数据结构：{ "PID (进程名)": { "TIME_WAIT": 10, "ESTABLISHED": 5 } }
    process_stats = defaultdict(Counter)
    total_state_counts = Counter()
    
    for conn in connections:
        state = conn.status
        pid = conn.pid if conn.pid else 0
        
        total_state_counts[state] += 1
        process_stats[pid][state] += 1

    # 输出全局状态
    print("-" * 60)
    print("【全局 TCP 状态统计】")
    for state, count in total_state_counts.items():
        if state in ['TIME_WAIT', 'SYN_SENT', 'CLOSE_WAIT'] and count > 100:
            print(f"  -> {state}: {count} 个 (⚠️ 异常堆积)")
        else:
            print(f"  -> {state}: {count} 个")
            
    # 输出罪魁祸首进程 (按连接总数排序)
    print("\n【异常进程排查 (Top 3)】")
    sorted_pids = sorted(process_stats.keys(), key=lambda p: sum(process_stats[p].values()), reverse=True)[:3]
    
    for pid in sorted_pids:
        stats = process_stats[pid]
        total_conns = sum(stats.values())
        
        # 尝试解析进程名
        if pid == 0:
            p_name = "System (系统内核托管)"
        else:
            try:
                p_name = psutil.Process(pid).name()
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                p_name = "Unknown"
                
        print(f"  [PID: {str(pid).ljust(5)}] {p_name.ljust(20)} | 总连接数: {total_conns}")
        
        # 打印该进程的具体状态分布
        state_str = ", ".join([f"{k}: {v}" for k, v in stats.items()])
        print(f"      -> 状态分布: {state_str}")
    print("-" * 60)

def start_active_probe():
    print(f"开始主动拨测网络健康度... (目标: {TEST_URL} | 超时: {TIMEOUT_SECONDS}s)\n")
    
    success_count = 0
    while True:
        try:
            # 发起轻量级的主动 HTTPS 请求
            req = urllib.request.Request(TEST_URL, method="HEAD") 
            urllib.request.urlopen(req, timeout=TIMEOUT_SECONDS)
            
            success_count += 1
            # 正常情况下静默运行，每成功 5 次打印一个心跳，避免刷屏
            if success_count % 5 == 0:
                print(f"[{time.strftime('%H:%M:%S')}] 网络心跳正常 (已连续成功 {success_count} 次)")
                
            time.sleep(CHECK_INTERVAL)
            
        except urllib.error.URLError as e:
            # DNS解析失败、连接被拒等
            print(f"\n[{time.strftime('%H:%M:%S')}] 🚨 拨测失败！底层连接建立异常: {e.reason}")
            take_tcp_snapshot()
            print("\n等待 5 秒后继续探测...\n")
            time.sleep(5)
            success_count = 0
            
        except TimeoutError:
            # 过滤层卡死最典型的特征：请求发出去石沉大海
            print(f"\n[{time.strftime('%H:%M:%S')}] 🚨 拨测超时！HTTPS 请求被底层阻塞。")
            take_tcp_snapshot()
            print("\n等待 5 秒后继续探测...\n")
            time.sleep(5)
            success_count = 0
            
        except Exception as e:
            print(f"\n[{time.strftime('%H:%M:%S')}] 🚨 发生未知的网络异常: {e}")
            take_tcp_snapshot()
            time.sleep(5)
            success_count = 0

if __name__ == "__main__":
    start_active_probe()