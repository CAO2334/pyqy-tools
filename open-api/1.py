import psutil
import time
from collections import defaultdict

# 常见端口与协议的映射字典
PROTOCOL_MAP = {
    80: "HTTP (网页/明文)",
    443: "HTTPS (加密网页/云盘/Steam Web)",
    8080: "HTTP/Proxy (代理)",
    21: "FTP (文件传输)",
    22: "SSH",
    53: "DNS (域名解析)",
    # Steam 常用端口段
    27015: "Steam (游戏/匹配)",
    27030: "Steam (P2P语音/直播)",
}

def get_protocol_name(port):
    if not port:
        return "本地监听/未连接"
    
    if port in PROTOCOL_MAP:
        return PROTOCOL_MAP[port]
    elif port >= 49152:
        return f"P2P/动态高位端口 ({port})"
    else:
        return f"其他协议端口 ({port})"

def monitor_protocol_explosion(interval=2, threshold=50):
    print(f"开始实时监控协议连接数... (刷新间隔 {interval}s，报警阈值 {threshold} 个连接)\n")
    
    while True:
        # 用于统计：{ "协议名称": { "进程名(PID)": 连接数 } }
        protocol_stats = defaultdict(lambda: defaultdict(int))
        
        # 抓取所有 IPv4 和 IPv6 连接
        try:
            connections = psutil.net_connections(kind='all')
        except psutil.AccessDenied:
            print("请以管理员权限运行此脚本以获取完整的网络连接信息！")
            break

        for conn in connections:
            # 过滤掉没有远端 IP 和端口的监听状态套接字
            if not conn.raddr:
                continue
                
            remote_port = conn.raddr.port
            protocol = get_protocol_name(remote_port)
            pid = conn.pid
            
            protocol_stats[protocol][pid] += 1
            
        # 终端输出逻辑
        print(f"[{time.strftime('%H:%M:%S')}] 当前网络连接协议分布:")
        explosion_detected = False
        
        for proto, pid_dict in protocol_stats.items():
            total_conns_for_proto = sum(pid_dict.values())
            
            # 如果某种协议的总连接数超过阈值，触发报警
            if total_conns_for_proto > threshold:
                explosion_detected = True
                print(f"  [!] 警告: {proto} 流量爆炸！(总连接数: {total_conns_for_proto})")
                
                # 找出占用该协议连接数最多的进程
                for pid, count in sorted(pid_dict.items(), key=lambda x: x[1], reverse=True)[:3]:
                    try:
                        if pid:
                            p_name = psutil.Process(pid).name()
                        else:
                            p_name = "System/Unknown"
                        print(f"      -> 罪魁祸首: {p_name} (PID: {pid}) - 发起了 {count} 个连接")
                    except psutil.NoSuchProcess:
                        pass
        
        if not explosion_detected:
            print("  -> 当前各协议并发正常。")
            
        print("-" * 60)
        time.sleep(interval)

if __name__ == "__main__":
    monitor_protocol_explosion(interval=2, threshold=80) # 阈值可根据实际情况调整