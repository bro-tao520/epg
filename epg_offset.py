import xml.etree.ElementTree as ET
import requests
import gzip
import re
from datetime import datetime, timedelta

# ================= 配置区域 =================

# 你的英文频道 M3U 链接（抽出来方便多个 EPG 源共用）
TV_M3U_URL = "https://www.dropbox.com/scl/fi/bmi02o7w4k4ss70mykji3/TV-List.m3u?rlkey=17oixu3vi7iyir2jad1eowsne&raw=1"

# 格式：{"name": "名称", "m3u": "M3U链接", "epg": "EPG链接", "offset": 时差偏移}
SOURCES = [
    {
        "name": "纯数字ID频道 (epg.pw 数字ID)",
        "m3u": TV_M3U_URL,
        "epg": "tvg-id",
        "offset": 0
    },
    # --- 以下为 epgshare01 补充源（按你实际用到的国家后缀增减即可） ---
    {
        "name": "美国 US2",
        "m3u": TV_M3U_URL,
        "epg": "https://epgshare01.online/epgshare01/epg_ripper_US2.xml.gz",
        "offset": 0
    },
    {
        "name": "英国 UK1",
        "m3u": TV_M3U_URL,
        "epg": "https://epgshare01.online/epgshare01/epg_ripper_UK1.xml.gz",
        "offset": 0
    },
    {
        "name": "荷兰 NL1",
        "m3u": TV_M3U_URL,
        "epg": "https://epgshare01.online/epgshare01/epg_ripper_NL1.xml.gz",
        "offset": 0
    },
    {
        "name": "捷克 CZ1",
        "m3u": TV_M3U_URL,
        "epg": "https://epgshare01.online/epgshare01/epg_ripper_CZ1.xml.gz",
        "offset": 0
    },
]

# 输出文件名
OUTPUT_FILENAME = "slim_fixed_epg.xml"

# ===========================================

def get_content(url):
    """下载内容，自动处理 gzip"""
    print(f"正在下载: {url} ...")
    try:
        # 加上 User-Agent 防止 epgshare01 拦截默认 python-requests 头
        headers = {"User-Agent": "Mozilla/5.0"}
        response = requests.get(url, headers=headers, timeout=60)
        response.raise_for_status()
        if url.endswith('.gz') or url.endswith('.GZ'):
            return gzip.decompress(response.content)
        else:
            return response.content
    except Exception as e:
        print(f"❌ 下载失败: {e}")
        return None

def extract_tvg_ids(m3u_content):
    """从 M3U 内容中提取所有的 tvg-id"""
    if not m3u_content:
        return set()
    text = m3u_content.decode('utf-8', errors='ignore')
    ids = set(re.findall(r'tvg-id="([^"]+)"', text))
    print(f"  - M3U 中共找到 {len(ids)} 个唯一的频道 ID (tvg-id)。")
    return ids

def merge_epg_data(epg_root, valid_ids, seen_channel_ids, completed_prog_ids, master_root, offset_hours):
    """提取出的公共合并逻辑，处理 XML 节点、时间偏移与跨源去重"""
    time_format = "%Y%m%d%H%M%S"
    added_channels = 0
    added_programmes = 0
    newly_matched_prog_ids = set()

    for child in epg_root:
        # --- 处理频道信息 <channel> ---
        if child.tag == 'channel':
            c_id = child.get('id')
            if c_id in valid_ids and c_id not in seen_channel_ids:
                master_root.append(child)
                seen_channel_ids.add(c_id)
                added_channels += 1
        
        # --- 处理节目单 <programme> ---
        elif child.tag == 'programme':
            p_id = child.get('channel')
            # 如果该频道在之前的 EPG 源中已经抓取过完整节目单，则跳过，防止重复
            if p_id in valid_ids and p_id not in completed_prog_ids:
                if offset_hours != 0:
                    for attr in ['start', 'stop']:
                        if attr in child.attrib:
                            original_time_str = child.attrib[attr]
                            time_part = original_time_str[:14]
                            timezone_part = original_time_str[14:]
                            
                            try:
                                dt = datetime.strptime(time_part, time_format)
                                new_dt = dt + timedelta(hours=offset_hours)
                                new_time_str = new_dt.strftime(time_format) + timezone_part
                                child.set(attr, new_time_str)
                            except ValueError:
                                pass
                master_root.append(child)
                added_programmes += 1
                newly_matched_prog_ids.add(p_id)

    return added_channels, added_programmes, newly_matched_prog_ids

def process_and_merge(source_conf, master_root, seen_channel_ids, completed_prog_ids, m3u_cache):
    """处理单个源，并将结果合并到 master_root 中"""
    print(f"\n>>> 开始处理: {source_conf['name']}")
    
    # 1. 获取 M3U 并提取 ID（同一链接使用缓存，避免重复下载 Dropbox）
    m3u_url = source_conf['m3u']
    if m3u_url not in m3u_cache:
        m3u_data = get_content(m3u_url)
        if not m3u_data:
            print("  - 跳过此源 (M3U 下载失败)")
            return
        m3u_cache[m3u_url] = extract_tvg_ids(m3u_data)
    else:
        print(f"  - 使用缓存的 M3U ID 列表 ({len(m3u_cache[m3u_url])} 个)")

    valid_ids = m3u_cache[m3u_url]
    if not valid_ids:
        print("  - 跳过此源 (未找到有效 tvg-id)")
        return

    # 过滤掉已经在前面源中抓到过节目单的频道，如果全部都抓完了直接跳过下载
    remaining_ids = valid_ids - completed_prog_ids
    if not remaining_ids:
        print("  - 所有频道均已在前置源中匹配完成，跳过此兜底源。")
        return

    offset_hours = source_conf.get('offset', 0)
    total_added_channels = 0
    total_added_programmes = 0

    # 2. 获取 EPG (区分常规模式和 tvg-id 逐个抓取模式)
    if source_conf['epg'] == "tvg-id":
        # 仅筛选纯数字 ID 走 epg.pw 接口
        numeric_ids = {cid for cid in remaining_ids if cid.isdigit()}
        print(f"  - 检测到 epg 为 'tvg-id'，开始逐个抓取 {len(numeric_ids)} 个纯数字 ID 频道...")
        today_str = datetime.now().strftime("%Y%m%d")
        
        for c_id in numeric_ids:
            url = f"https://epg.pw/api/epg.xml?lang=en&date={today_str}&channel_id={c_id}"
            epg_data = get_content(url)
            if not epg_data:
                continue
            
            try:
                try:
                    epg_root = ET.fromstring(epg_data)
                except:
                    epg_root = ET.fromstring(epg_data.decode('utf-8', errors='ignore'))
            except ET.ParseError as e:
                print(f"  - XML 解析失败 ({c_id}): {e}")
                continue
            
            c, p, matched = merge_epg_data(epg_root, numeric_ids, seen_channel_ids, completed_prog_ids, master_root, offset_hours)
            total_added_channels += c
            total_added_programmes += p
            completed_prog_ids.update(matched)

    else:
        epg_data = get_content(source_conf['epg'])
        if not epg_data:
            print("  - 跳过此源 (EPG 下载失败)")
            return

        print("  - 正在解析 XMLTV 数据...")
        try:
            try:
                epg_root = ET.fromstring(epg_data)
            except:
                epg_root = ET.fromstring(epg_data.decode('utf-8', errors='ignore'))
        except ET.ParseError as e:
            print(f"  - XML 解析失败: {e}")
            return

        print(f"  - 正在合并数据 (待匹配频道 {len(remaining_ids)} 个, 时差偏移: {offset_hours} 小时)...")
        c, p, matched = merge_epg_data(epg_root, remaining_ids, seen_channel_ids, completed_prog_ids, master_root, offset_hours)
        total_added_channels += c
        total_added_programmes += p
        completed_prog_ids.update(matched)

    print(f"  - 本源处理完成: 新增频道 {total_added_channels} 个, 节目单 {total_added_programmes} 条")

if __name__ == "__main__":
    master_root = ET.Element("tv")
    master_root.set("generator-info-name", "EPG-Merger-Bot")
    master_root.set("generator-info-url", "https://github.com/")
    
    all_seen_ids = set()
    completed_prog_ids = set()
    m3u_cache = {}

    for conf in SOURCES:
        process_and_merge(conf, master_root, all_seen_ids, completed_prog_ids, m3u_cache)

    if len(master_root) > 0:
        print(f"\n正在保存合并后的文件: {OUTPUT_FILENAME} ...")
        tree = ET.ElementTree(master_root)
        tree.write(OUTPUT_FILENAME, encoding="UTF-8", xml_declaration=True)
        print("✅ 所有任务完成！")
    else:
        print("\n⚠️ 警告: 生成的内容为空，未保存文件。")
